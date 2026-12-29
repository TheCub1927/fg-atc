import asyncio
import os
import re
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
import edge_tts
from airports.runway_picker import PHONETIC_MAP
from atc_engine.runway import runway_state
from flightgear.models import AircraftContext
from config import cfg

ATIS_LETTERS = list("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
SILENT_GAP_SEC = cfg.audio.atis_pause  # Realistic pause between ATIS repeats

# Standard sea-level pressure in hPa; used when live pressure isn't available from the sim UDP stream.
DEFAULT_QNH_HPA = 1013.25
HPA_TO_INHG = 0.02953  # 1 hPa = 0.02953 inHg
INHG_TO_HPA = 33.8639  # 1 inHg = 33.8639 hPa
SM_TO_KM = 1.60934  # 1 statute mile = 1.60934 km

# Try the dedicated METAR library; fall back to hand-parsing if unavailable.
try:
    from metar.Metar import Metar as _MetarLib
except ImportError:
    _MetarLib = None

def _clean_metar(raw: str) -> str:
    """Strip FlightGear/NOAA leading timestamps (e.g., '2026/12/29 09:00 HUEN ...' -> 'HUEN ...')."""
    if not raw:
        return ""
    # Find the first 4-letter ICAO code followed by a 6-digit Zulu timestamp (DDHHMMZ)
    m = re.search(r"\b([A-Z]{4}\s+\d{6}Z\b.*)", raw.strip())
    if m:
        return m.group(1)
    return raw.strip()

def _lib_to_metardata(metar: str, year: int | None = None, month: int | None = None, obs_time_hhmm: str = "") -> "MetarData | None":
    """Convert a metar-lib Metar object into our MetarData, or None on failure."""
    if _MetarLib is None:
        return None
    try:
        m = _MetarLib(metar, month=month, year=year)
    except Exception:
        return None

    d = MetarData(raw=metar, obs_time_hhmm=obs_time_hhmm)

    # Wind: direction and speed are Datatype objects; use .value() to extract numbers.
    wd = getattr(m, "wind_dir", None)
    if wd is not None:
        try:
            d.wind_dir = int(wd.value())
        except (ValueError, TypeError, AttributeError):
            pass
    ws = getattr(m, "wind_speed", None)
    if ws is not None:
        try:
            d.wind_kts = int(ws.value("KT"))
        except (ValueError, TypeError, AttributeError):
            pass

    # Visibility: Datatype distance; extract meters via .value("M").
    vis = getattr(m, "vis", None)
    if vis is not None:
        try:
            vis_m = int(vis.value("M"))
            if vis_m >= 9999:
                d.visibility_km = 10.0
                d.visibility_spoken = "visibility ten kilometers or more"
            else:
                d.visibility_km = vis_m / 1000.0
                d.visibility_spoken = f"visibility {_speak_number(vis_m)} meters"
        except (ValueError, TypeError, AttributeError):
            pass

    # Clouds: list of (coverage_str, height_distance_obj_or_None, cloud_type_str_or_None).
    sky = getattr(m, "sky", None) or []
    cloud_parts: list[str] = []
    for entry in sky:
        try:
            cov = entry[0]
            hgt = entry[1]
            hgt_ft = int(hgt.value("FT")) if hgt is not None else 0
            cloud_parts.append(f"{cov.lower()} clouds at {_speak_feet(hgt_ft)} feet")
        except (IndexError, TypeError, ValueError, AttributeError):
            continue
    if cloud_parts:
        d.clouds_spoken = ". ".join(cloud_parts) + "."
    elif d.visibility_spoken == "visibility ten kilometers or more":
        d.clouds_spoken = "no significant cloud."

    # Temperature / dew point: Datatype temperature; extract Celsius via .value("C").
    t = getattr(m, "temp", None)
    if t is not None:
        try:
            d.temp_c = int(t.value("C"))
        except (ValueError, TypeError, AttributeError):
            pass
    dp = getattr(m, "dewpt", None)
    if dp is not None:
        try:
            d.dew_c = int(dp.value("C"))
        except (ValueError, TypeError, AttributeError):
            pass

    # Pressure: Datatype pressure; extract hPa via .value("HPA") and inHg via .value("IN").
    press = getattr(m, "press", None)
    if press is not None:
        try:
            d.qnh_hpa = int(round(float(press.value("HPA"))))
            d.qnh_inhg = round(float(press.value("IN")), 2)
        except (ValueError, TypeError, AttributeError):
            pass

    return d


@dataclass
class MetarData:
    """Parsed METAR fields, all optional — missing values fall back to defaults."""
    raw: str = ""
    obs_time_hhmm: str = ""
    wind_dir: int | None = None
    wind_kts: int | None = None
    visibility_km: float | None = None
    visibility_spoken: str = ""
    clouds_spoken: str = ""
    temp_c: int | None = None
    dew_c: int | None = None
    qnh_hpa: float | None = None
    qnh_inhg: float | None = None

def _split_metar_prefix(raw: str) -> tuple[str, int | None, int | None, str]:
    """Extract (clean_metar, year, month, obs_time_hhmm) from a FlightGear/NOAA METAR string."""
    if not raw:
        return "", None, None, ""
    text = raw.strip()

    # Check for leading 'YYYY/MM/DD HH:MM' header
    year, month = None, None
    hdr = re.match(r"^(\d{4})/(\d{2})/\d{2}\s+\d{2}:\d{2}\s+(.*)", text)
    if hdr:
        year = int(hdr.group(1))
        month = int(hdr.group(2))
        text = hdr.group(3).strip()

    # Locate the 4-letter ICAO + DDHHMMZ group
    m = re.search(r"\b([A-Z]{4}\s+\d{2}(\d{4})Z\b.*)", text)
    if m:
        return m.group(1), year, month, m.group(2)

    return text, year, month, ""

def _speak_number(value: int | float) -> str:
    """Speak a number digit by digit, preserving a single decimal point."""
    s = f"{value:g}"
    parts: list[str] = []
    for ch in s:
        if ch == ".":
            parts.append("point")
        elif ch.isalnum():
            parts.append(PHONETIC_MAP.get(ch, ch))
    return " ".join(parts)


def _speak_feet(feet: int) -> str:
    """Speak an altitude in feet, e.g. 2500 -> 'two thousand five hundred'."""
    hundreds = feet // 100
    if hundreds == 0:
        return "zero"
    return _speak_number(hundreds) + " hundred"


def parse_metar(metar: str) -> MetarData:
    """Parse a raw METAR string into structured fields.

    Uses the `metar` library when installed; falls back to hand-parsing.
    Handles both US (A#### inHg, SM visibility) and international (Q#### hPa, meter visibility)
    formats, plus CAVOK and VRB wind.
    """
    # 1. Try the dedicated library first
    clean_metar, year, month, obs_hhmm = _split_metar_prefix(metar)
    if _MetarLib is not None:
        d = _lib_to_metardata(clean_metar, year=year, month=month, obs_time_hhmm=obs_hhmm)
        if d is not None and (d.wind_dir is not None or d.qnh_hpa is not None or d.temp_c is not None):
            return d

    # 2. Hand-parse fallback
    data = MetarData(raw=clean_metar, obs_time_hhmm=obs_hhmm)
    if not metar:
        return data

    tokens = metar.split()
    idx = 0

    # Skip station identifier (4-letter ICAO)
    if idx < len(tokens) and re.fullmatch(r"[A-Z]{4}", tokens[idx]):
        idx += 1

    # Skip time group (DDHHMMZ)
    if idx < len(tokens) and re.fullmatch(r"\d{6}Z", tokens[idx]):
        idx += 1

    # Wind: DDDffKT, DDDffGggKT, or VRBffKT
    if idx < len(tokens):
        m = re.fullmatch(r"(\d{3})(\d{2})(?:G\d{2})?KT", tokens[idx])
        if m:
            data.wind_dir = int(m.group(1))
            data.wind_kts = int(m.group(2))
            idx += 1
        elif re.fullmatch(r"VRB\d{2}KT", tokens[idx]):
            data.wind_kts = int(tokens[idx][3:5])
            idx += 1

    # Visibility: CAVOK, XSM, X.XSM, X/YSM, XXXXM, or 9999
    if idx < len(tokens):
        tok = tokens[idx]
        if tok == "CAVOK":
            data.visibility_km = 10.0
            data.visibility_spoken = "visibility ten kilometers or more"
            idx += 1
        else:
            m = re.fullmatch(r"(\d+(?:\.\d+)?)SM", tok)
            if m:
                sm = float(m.group(1))
                data.visibility_km = sm * SM_TO_KM
                spoken = _speak_number(sm) if sm != int(sm) else _speak_number(int(sm))
                data.visibility_spoken = f"visibility {spoken} miles"
                idx += 1
            else:
                m = re.fullmatch(r"(\d+)/(\d+)SM", tok)
                if m:
                    sm = int(m.group(1)) / int(m.group(2))
                    data.visibility_km = sm * SM_TO_KM
                    data.visibility_spoken = f"visibility {m.group(1)} over {m.group(2)} miles"
                    idx += 1
                else:
                    m = re.fullmatch(r"(\d{4})", tok)
                    if m:
                        val = int(m.group(1))
                        if val == 9999:
                            data.visibility_km = 10.0
                            data.visibility_spoken = "visibility ten kilometers or more"
                        else:
                            data.visibility_km = val / 1000.0
                            data.visibility_spoken = f"visibility {_speak_number(val)} meters"
                        idx += 1

    # Clouds: FEW/SCT/BKN/OVC ###, VV ###, or SKC/CLR/NSC
    cloud_parts: list[str] = []
    while idx < len(tokens):
        tok = tokens[idx]
        m = re.fullmatch(r"(FEW|SCT|BKN|OVC)(\d{3})", tok)
        if m:
            cloud_parts.append(f"{m.group(1).lower()} clouds at {_speak_feet(int(m.group(2)) * 100)} feet")
            idx += 1
            continue
        m = re.fullmatch(r"VV(\d{3})", tok)
        if m:
            cloud_parts.append(f"vertical visibility {_speak_feet(int(m.group(2)) * 100)} feet")
            idx += 1
            continue
        if tok in ("SKC", "CLR", "NSC"):
            cloud_parts.append("sky clear")
            idx += 1
            continue
        break  # not a cloud group
    if cloud_parts:
        data.clouds_spoken = ". ".join(cloud_parts)
    elif data.visibility_spoken == "visibility ten kilometers or more":
        data.clouds_spoken = "no significant cloud"

    # Temperature / dew point: TT/TD or MTT/MTD
    while idx < len(tokens):
        tok = tokens[idx]
        m = re.fullmatch(r"(M?\d{2})/(M?\d{2})", tok)
        if m:
            t = int(m.group(1))
            d = int(m.group(2))
            data.temp_c = -t if m.group(1).startswith("M") else t
            data.dew_c = -d if m.group(2).startswith("M") else d
            idx += 1
            continue
        break

    # QNH: A#### (inHg x100) or Q#### (hPa)
    while idx < len(tokens):
        tok = tokens[idx]
        m = re.fullmatch(r"A(\d{4})", tok)
        if m:
            inhg = int(m.group(1)) / 100.0
            data.qnh_inhg = inhg
            data.qnh_hpa = inhg * INHG_TO_HPA
            idx += 1
            continue
        m = re.fullmatch(r"Q(\d{4})", tok)
        if m:
            hpa = int(m.group(1))
            data.qnh_hpa = float(hpa)
            data.qnh_inhg = hpa * HPA_TO_INHG
            idx += 1
            continue
        break

    return data


class ATISBroadcaster:
    def __init__(self):
        self.start_time = time.time()
        self.last_hour = -1
        self.letter_idx = datetime.now(timezone.utc).hour % 26
        self.cached_icao = ""
        self.cached_text = ""
        self.last_rwy = ""
        self.last_wind_dir = -1
        self.last_wind_kts = -1
        self.last_qnh_hpa = -1.0
        self.last_metar = ""
        self._last_sources: tuple | None = None
        self.audio_path = os.path.join(tempfile.gettempdir(), "fg_ai_atis_cache.mp3")
        self.audio_ready = False
        self.audio_duration_sec = 20.0
        self._build_lock = asyncio.Lock()

    def _speak_digits(self, text: str) -> str:
        """Speak each digit/letter phonetically (runway IDs, times, etc.)."""
        return " ".join(PHONETIC_MAP.get(ch, ch) for ch in text if ch.isalnum())

    def get_current_letter(self) -> str:
        return PHONETIC_MAP[ATIS_LETTERS[self.letter_idx % 26]]

    def _qnh_inhg_spoken(self, qnh_hpa: float) -> str:
        """Convert hPa to inches of mercury and speak as a two-decimal value."""
        inhg = round(qnh_hpa * HPA_TO_INHG, 2)
        return _speak_number(inhg)

    def _metar_changed(self, metar: MetarData) -> bool:
        """Detects a SPECI-worthy change from METAR data (wind, pressure, visibility, clouds)."""
        if not self.last_metar:
            return False
        old = parse_metar(self.last_metar)
        if metar.wind_dir is not None and old.wind_dir is not None:
            if abs(metar.wind_dir - old.wind_dir) >= 20:
                return True
        if metar.wind_kts is not None and old.wind_kts is not None:
            if abs(metar.wind_kts - old.wind_kts) >= 5:
                return True
        if metar.qnh_hpa is not None and old.qnh_hpa is not None:
            if abs(metar.qnh_hpa - old.qnh_hpa) >= 1.0:
                return True
        if metar.visibility_km is not None and old.visibility_km is not None:
            if abs(metar.visibility_km - old.visibility_km) >= 1.0:
                return True
        return False

    def _weather_shifted(self, active_rwy_id: str, wind_dir: int, wind_kts: int,
                         qnh_hpa: float = -1.0) -> bool:
        """Detects a SPECI-worthy change (runway flip, >= 20 deg wind shift, >= 5 kt speed change,
        or pressure change of >= 1 hPa)."""
        if not self.last_rwy:
            return False
        if active_rwy_id != self.last_rwy:
            return True
        dir_diff = abs((wind_dir - self.last_wind_dir + 180) % 360 - 180)
        if wind_kts >= 3 and dir_diff >= 20:
            return True
        if abs(wind_kts - self.last_wind_kts) >= 5:
            return True
        if self.last_qnh_hpa > 0 and abs(qnh_hpa - self.last_qnh_hpa) >= 1.0:
            return True
        return False

    def build_atis_script(self, ctx: AircraftContext) -> tuple[str, bool]:
        """Returns (script_text, needs_audio_rebuild).

        Builds a complete ATIS broadcast: airport name, information letter, Zulu time,
        wind, visibility, sky condition, temperature/dew point, QNH (hPa + inHg),
        active runway, approach in use, and the initial-contact advisory.

        Uses live METAR from /environment/metar/data when available; falls back to
        hardcoded standard values otherwise.
        """
        now = datetime.now(timezone.utc)
        active_rwy = runway_state.active(ctx)
        rwy_id = str(active_rwy["id"])
        changed = False

        metar_raw = ctx.sim.metar.strip() if ctx.sim.metar else ""
        metar = parse_metar(metar_raw) if metar_raw else None

        # Derive observation HHMM and hour from METAR when available; otherwise use UTC clock
        obs_hhmm = metar.obs_time_hhmm if (metar and metar.obs_time_hhmm) else now.strftime("%H%M")
        obs_hour = int(obs_hhmm[:2])

        # Resolve weather values: METAR first, then sim telemetry, then defaults.
        # Wind always comes from the sim, as for the controller: a saved METAR can be hours old
        wind_dir = int(ctx.sim.wind_dir)
        wind_kts = int(ctx.sim.wind_kts)

        if metar and metar.qnh_hpa is not None:
            qnh_hpa = metar.qnh_hpa
        else:
            qnh_hpa = DEFAULT_QNH_HPA

        # --- Logging: document why each value fell back, only when sources change ---
        if metar_raw:
            wind_src = "sim telemetry"
            qnh_src = "METAR" if (metar and metar.qnh_hpa is not None) else "default"
            vis_src = "METAR" if (metar and metar.visibility_spoken) else "default"
            cloud_src = "METAR" if (metar and metar.clouds_spoken) else "default"
            temp_src = "METAR" if (metar and metar.temp_c is not None and metar.dew_c is not None) else "default"
        else:
            wind_src = "sim telemetry"
            qnh_src = "default"
            vis_src = "default"
            cloud_src = "default"
            temp_src = "default"

        sources = (wind_src, qnh_src, vis_src, cloud_src, temp_src)
        if sources != self._last_sources:
            self._last_sources = sources
            if metar_raw:
                print(
                    f"[ATIS] Weather sources — wind:{wind_src} qnh:{qnh_src} "
                    f"visibility:{vis_src} clouds:{cloud_src} temp/dew:{temp_src}"
                )
            else:
                print(
                    f"[ATIS] No METAR from FlightGear (check --generic=socket,out includes /environment/metar/data). "
                    f"Using sim telemetry wind + default QNH {DEFAULT_QNH_HPA} hPa."
                )

        if self.cached_icao != ctx.airport_icao:
            self.cached_icao = ctx.airport_icao
            self.last_hour = obs_hour
            self.letter_idx = obs_hour % 26
            changed = True
        elif obs_hour != self.last_hour:
            self.last_hour = obs_hour
            self.letter_idx = (self.letter_idx + 1) % 26
            changed = True
        elif self._weather_shifted(rwy_id, wind_dir, wind_kts, qnh_hpa):
            # SPECI update: wind shift, active runway change, or pressure change mid-flight.
            self.letter_idx = (self.letter_idx + 1) % 26
            changed = True

        # METAR-specific changes (even when sim wind/pressure look stable)
        if metar and metar.raw != self.last_metar and self._metar_changed(metar):
            self.letter_idx = (self.letter_idx + 1) % 26
            changed = True

        if not changed and self.cached_text:
            return self.cached_text, False

        self.last_rwy = rwy_id
        self.last_wind_dir = wind_dir
        self.last_wind_kts = wind_kts
        self.last_qnh_hpa = qnh_hpa
        if metar:
            self.last_metar = metar.raw

        info_letter = self.get_current_letter()
        obs_hhmm = metar.obs_time_hhmm if (metar and metar.obs_time_hhmm) else now.strftime("%H%M")
        zulu_time = f"{self._speak_digits(obs_hhmm)} Zulu"
        rwy_spoken = self._speak_digits(rwy_id)

        if wind_kts < 3:
            wind_spoken = "Wind calm"
        else:
            wind_spoken = f"Wind {self._speak_digits(f'{wind_dir:03d}')} degrees at {wind_kts} knots"

        if metar and metar.visibility_spoken:
            visibility_spoken = metar.visibility_spoken
        else:
            visibility_spoken = "Visibility one zero kilometers or more"

        if metar and metar.clouds_spoken:
            cloud_spoken = metar.clouds_spoken
        else:
            cloud_spoken = "Few clouds at two thousand five hundred feet"

        if metar and metar.temp_c is not None and metar.dew_c is not None:
            temp_sign = "minus " if metar.temp_c < 0 else ""
            dew_sign = "minus " if metar.dew_c < 0 else ""
            temp_spoken = f"Temperature {temp_sign}{abs(metar.temp_c)}, dew point {dew_sign}{abs(metar.dew_c)}"
        else:
            temp_spoken = "Temperature two four, dew point one six"

        if metar and metar.qnh_hpa is not None and metar.qnh_inhg is not None:
            qnh_spoken = (f"QNH {_speak_number(metar.qnh_hpa)} hectopascals, "
                          f"{_speak_number(metar.qnh_inhg)} inches")
        else:
            qnh_inhg = self._qnh_inhg_spoken(qnh_hpa)
            qnh_spoken = (f"QNH {_speak_number(qnh_hpa)} hectopascals or {qnh_inhg} inches of mercury")

        self.cached_text = (
            f"{ctx.airport_name} Information {info_letter}. "
            f"Time {zulu_time}. "
            f"{wind_spoken}. "
            f"{visibility_spoken}. "
            f"{cloud_spoken}. "
            f"{temp_spoken}. "
            f"{qnh_spoken}. "
            f"Runway in use {rwy_spoken}. "
            f"Approach in use Runway {rwy_spoken}. "
            f"Advise on initial contact you have Information {info_letter}."
        )
        self.audio_ready = False
        return self.cached_text, True

    async def _probe_duration(self, path: str) -> float:
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await proc.communicate()
            val = float(out.decode().strip())
            if val > 1.0:
                return val
        except Exception:
            pass
        return max(15.0, len(self.cached_text) / 14.0)

    async def ensure_cached(self, ctx: AircraftContext):
        """Downloads/caches ATIS MP3 in the background as soon as an ATIS airport is detected."""
        if "ATIS" not in ctx.facilities:
            return

        text, needs_rebuild = self.build_atis_script(ctx)
        if not needs_rebuild and self.audio_ready and os.path.exists(self.audio_path):
            return

        async with self._build_lock:
            if self.audio_ready and os.path.exists(self.audio_path) and self.cached_icao == ctx.airport_icao:
                return
            tmp_new = self.audio_path + ".tmp.mp3"
            communicate = edge_tts.Communicate(text, cfg.audio.voice, rate=cfg.audio.rate)
            await communicate.save(tmp_new)
            os.replace(tmp_new, self.audio_path)
            self.audio_duration_sec = await self._probe_duration(self.audio_path)
            self.audio_ready = True

    async def get_live_stream(self, ctx: AircraftContext) -> tuple[str, float, float, str]:
        """Returns (mp3_path, start_offset_sec, silence_wait_sec, full_text)."""
        await self.ensure_cached(ctx)
        cycle_sec = self.audio_duration_sec + SILENT_GAP_SEC
        offset_sec = (time.time() - self.start_time) % cycle_sec

        if offset_sec >= self.audio_duration_sec:
            silence_wait = cycle_sec - offset_sec
            return self.audio_path, 0.0, silence_wait, self.cached_text

        if offset_sec < 1.0:
            offset_sec = 0.0

        return self.audio_path, offset_sec, 0.0, self.cached_text


atis_broadcaster = ATISBroadcaster()
