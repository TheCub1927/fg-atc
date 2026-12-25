import asyncio
import os
import tempfile
import time
from datetime import datetime, timezone
import edge_tts
from airports.runway_picker import PHONETIC_MAP, pick_active_runway
from flightgear.models import AircraftContext
from config import cfg

ATIS_LETTERS = list("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
SILENT_GAP_SEC = cfg.audio.atis_pause  # Realistic pause between ATIS repeats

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
        self.audio_path = os.path.join(tempfile.gettempdir(), "fg_ai_atis_cache.mp3")
        self.audio_ready = False
        self.audio_duration_sec = 20.0
        self._build_lock = asyncio.Lock()

    def _speak_digits(self, text: str) -> str:
        return " ".join(PHONETIC_MAP.get(ch, ch) for ch in text if ch.isalnum())

    def get_current_letter(self) -> str:
        return PHONETIC_MAP[ATIS_LETTERS[self.letter_idx % 26]]

    def _weather_shifted(self, active_rwy_id: str, wind_dir: int, wind_kts: int) -> bool:
        """Detects a SPECI-worthy change (runway flip, >= 20 deg wind shift, or >= 5 kt speed change)."""
        if not self.last_rwy:
            return False
        if active_rwy_id != self.last_rwy:
            return True
        dir_diff = abs((wind_dir - self.last_wind_dir + 180) % 360 - 180)
        if wind_kts >= 3 and dir_diff >= 20:
            return True
        if abs(wind_kts - self.last_wind_kts) >= 5:
            return True
        return False

    def build_atis_script(self, ctx: AircraftContext) -> tuple[str, bool]:
        """Returns (script_text, needs_audio_rebuild)."""
        now = datetime.now(timezone.utc)
        current_hour = now.hour
        active_rwy = pick_active_runway(ctx.runways, ctx.sim.wind_dir, ctx.sim.wind_kts)
        rwy_id = str(active_rwy["id"])
        wind_dir = int(ctx.sim.wind_dir)
        wind_kts = int(ctx.sim.wind_kts)
        changed = False

        if self.cached_icao != ctx.airport_icao:
            self.cached_icao = ctx.airport_icao
            self.last_hour = current_hour
            self.letter_idx = current_hour % 26
            changed = True
        elif current_hour != self.last_hour:
            self.last_hour = current_hour
            self.letter_idx = (self.letter_idx + 1) % 26
            changed = True
        elif self._weather_shifted(rwy_id, wind_dir, wind_kts):
            # SPECI update: wind shift or active runway changed mid-flight!
            self.letter_idx = (self.letter_idx + 1) % 26
            changed = True

        if not changed and self.cached_text:
            return self.cached_text, False

        self.last_rwy = rwy_id
        self.last_wind_dir = wind_dir
        self.last_wind_kts = wind_kts

        info_letter = self.get_current_letter()
        zulu_time = f"{self._speak_digits(now.strftime('%H%M'))} Zulu"
        rwy_spoken = self._speak_digits(rwy_id)

        if wind_kts < 3:
            wind_spoken = "Wind calm"
        else:
            wind_spoken = f"Wind {self._speak_digits(f'{wind_dir:03d}')} degrees at {wind_kts} knots"

        qnh_spoken = self._speak_digits("1013")

        self.cached_text = (
            f"{ctx.airport_name} Information {info_letter}. "
            f"Time {zulu_time}. "
            f"Runway in use {rwy_spoken}. "
            f"{wind_spoken}. "
            f"Visibility one zero kilometers, few clouds at two thousand five hundred feet. "
            f"Temperature two four, dew point one six. "
            f"QNH {qnh_spoken} hectopascals. "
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
