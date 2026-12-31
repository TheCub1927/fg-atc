import csv
import glob
import gzip
import io
import json
import math
import os
import re
import sqlite3
import sys
import tomllib
import urllib.request
from functools import lru_cache
from typing import Any

from config import cfg

OURAIRPORTS_FREQ_URL = "https://davidmegginson.github.io/ourairports-data/airport-frequencies.csv"
FREQ_CACHE_FILE = os.path.join(cfg.cache_dir, "global_frequencies.json")

OURAIRPORTS_TYPE_MAP = {
    "ATIS": "ATIS",
    "AWOS": "ATIS",
    "ASOS": "ATIS",
    "GND": "GND",
    "GROUND": "GND",
    "TWR": "TWR",
    "TOWER": "TWR",
    "APP": "APP",
    "APPROACH": "APP",
    "DEP": "DEP",
    "DEPARTURE": "DEP",
    "CLD": "DEL",
    "DEL": "DEL",
    "UNIC": "UNICOM",
    "UNICOM": "UNICOM",
    "CTAF": "CTAF",
}

@lru_cache(maxsize=1)
def _load_global_frequencies() -> dict[str, dict[str, float]]:
    """Loads global airport frequencies from local JSON cache, downloading once from OurAirports if missing."""
    if os.path.isfile(FREQ_CACHE_FILE) and os.path.getsize(FREQ_CACHE_FILE) > 1000:
        try:
            with open(FREQ_CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"[Global Frequencies Cache Corrupt, re-downloading]: {e}")

    print("[Global Frequencies]: Downloading worldwide airport frequencies from OurAirports...")
    global_freqs: dict[str, dict[str, float]] = {}
    try:
        req = urllib.request.Request(OURAIRPORTS_FREQ_URL, headers={"User-Agent": "FlightGear-AI-ATC/1.0"})
        with urllib.request.urlopen(req, timeout=15.0) as resp:
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status}")
            text = resp.read().decode("utf-8", errors="ignore")
            reader = csv.DictReader(io.StringIO(text))
            for row in reader:
                icao = (row.get("airport_ident") or "").strip().upper()
                raw_type = (row.get("type") or "").strip().upper()
                freq_str = (row.get("frequency_mhz") or "").strip()

                role = OURAIRPORTS_TYPE_MAP.get(raw_type)
                if not icao or not role or not freq_str:
                    continue
                try:
                    mhz = round(float(freq_str), 3)
                    global_freqs.setdefault(icao, {}).setdefault(role, mhz)
                except ValueError:
                    continue

        if len(global_freqs) < 1000:
            raise RuntimeError(f"Unexpectedly small dataset ({len(global_freqs)} airports)")

        os.makedirs(cfg.cache_dir, exist_ok=True)
        with open(FREQ_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(global_freqs, f)
        print(f"[Global Frequencies]: Saved {len(global_freqs):,} airports to {FREQ_CACHE_FILE}")
    except Exception as e:
        print(f"[Global Frequencies Error]: Download failed ({e}). Falling back to FlightGear NavData only.")

    return global_freqs

@lru_cache(maxsize=16)
def get_nearby_airport_names(lat_round: float, lon_round: float) -> list[str]:
    """Returns real airport names within ~240 NM to prime Whisper's vocabulary."""
    cache_path = _find_navdata_cache()
    if not cache_path:
        return []
    try:
        uri = f"file:{cache_path}?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=1.0) as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT DISTINCT name FROM positioned
                WHERE type IN (1, 2, 3)
                  AND lat BETWEEN ? AND ?
                  AND lon BETWEEN ? AND ?
                LIMIT 40
                """,
                (lat_round - 4.0, lat_round + 4.0, lon_round - 4.0, lon_round + 4.0),
            )
            return [row[0].title().strip() for row in cur.fetchall() if row[0]]
    except Exception:
        return []


def airports_near(lat: float, lon: float, radius_nm: float) -> list[tuple[str, float, float, float]]:
    """(icao, lat, lon, distance NM) of land airports within radius_nm, nearest first."""
    cache_path = _find_navdata_cache()
    if not cache_path:
        return []
    dlat = radius_nm / 60.0
    cos_lat = max(0.1, math.cos(math.radians(lat)))
    try:
        with sqlite3.connect(f"file:{cache_path}?mode=ro", uri=True, timeout=1.0) as conn:
            rows = conn.execute(
                "SELECT ident, lat, lon FROM positioned WHERE type = 1 "
                "AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?",
                (lat - dlat, lat + dlat, lon - dlat / cos_lat, lon + dlat / cos_lat)).fetchall()
    except Exception as e:
        print(f"[Nearby Airports Error]: {e}")
        return []
    found = [(i.upper(), a, o, math.hypot((a - lat) * 60.0, (o - lon) * 60.0 * cos_lat)) for i, a, o in rows]
    return sorted((f for f in found if f[3] <= radius_nm), key=lambda f: f[3])


def find_nearest_airport_icao(lat: float, lon: float) -> tuple[str, float]:
    """Finds the closest airport ICAO and distance (NM) from live GPS coordinates."""
    cache_path = _find_navdata_cache()
    if not cache_path or lat is None or lon is None:
        return "UNKNOWN", 999.0

    try:
        uri = f"file:{cache_path}?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=1.0) as conn:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT ident, lat, lon
                FROM positioned
                WHERE type IN (1, 2, 3)
                  AND lat BETWEEN ? AND ?
                  AND lon BETWEEN ? AND ?
                """,
                (lat - 1.5, lat + 1.5, lon - 1.5, lon + 1.5),
            )
            best_icao = "UNKNOWN"
            best_dist_nm = 999.0
            cos_lat = math.cos(math.radians(lat))

            for ident, a_lat, a_lon in cur.fetchall():
                dlat = (a_lat - lat) * 60.0
                dlon = (a_lon - lon) * 60.0 * cos_lat
                dist_nm = math.hypot(dlat, dlon)
                if dist_nm < best_dist_nm:
                    best_dist_nm = dist_nm
                    best_icao = ident.upper()

            return best_icao, round(best_dist_nm, 1)
    except Exception as e:
        print(f"[Nearest Airport Error]: {e}")
        return "UNKNOWN", 999.0


# FlightGear positioned.type codes for radio stations (maps AWOS/ASOS to ATIS so automated weather broadcasts work)
FG_COMM_TYPES = {
    20: "ATIS",
    21: "ATIS",
    22: "UNICOM",
    23: "DEL",
    24: "TWR",
    25: "GND",
    26: "DEP",
    27: "APP",
}

def _find_navdata_cache() -> str | None:
    if os.getenv("FG_HOME"):
        fg_home = os.environ["FG_HOME"]
    elif sys.platform == "win32":
        fg_home = os.path.join(os.getenv("APPDATA", ""), "flightgear.org")
    elif sys.platform == "darwin":
        fg_home = os.path.expanduser("~/Library/Application Support/FlightGear")
    else:
        fg_home = os.path.expanduser("~/.fgfs")

    caches = glob.glob(os.path.join(fg_home, "navdata_*.cache"))
    return max(caches, key=os.path.getmtime) if caches else None

APT_DAT_COMM_CODES = {
    "50": "ATIS",
    "51": "CTAF",
    "52": "DEL",
    "53": "GND",
    "54": "TWR",
    "55": "APP",
    "56": "DEP",
}



def _discover_custom_apt_files() -> list[str]:
    """Finds all active custom scenery NavData/apt/*.dat(.gz) files from fgfs.log & Launcher config."""
    scenery_dirs: list[str] = []

    if os.getenv("FG_SCENERY"):
        scenery_dirs.extend(os.environ["FG_SCENERY"].split(os.pathsep))

    cache_path = _find_navdata_cache()
    if cache_path:
        fg_home = os.path.dirname(cache_path)

        # 1. Read fgfs.log (FlightGear logs every active scenery directory at startup)
        fgfs_log = os.path.join(fg_home, "fgfs.log")
        if os.path.isfile(fgfs_log):
            try:
                with open(fgfs_log, "r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        if "scenery" in line.lower() or "navdata" in line.lower():
                            for match in re.findall(r"(/[^\s\"']+|[A-Za-z]:\\[^\s\"']+)", line):
                                cand = match.rstrip(".,;)")
                                if os.path.isdir(cand):
                                    scenery_dirs.append(cand)
            except Exception:
                pass

    # 2. Scan FlightGear Qt Launcher config (~/.config/FlightGear/FlightGear.conf)
    qt_conf = (
        os.path.join(os.getenv("APPDATA", ""), "flightgear.org", "FlightGear.ini")
        if sys.platform == "win32"
        else os.path.expanduser("~/.config/FlightGear/FlightGear.conf")
    )
    if os.path.isfile(qt_conf):
        try:
            with open(qt_conf, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if "scenery" in line.lower():
                        for match in re.findall(r"(/[^\s\"',)]+|[A-Za-z]:\\[^\s\"',)]+)", line):
                            if os.path.isdir(match):
                                scenery_dirs.append(match)
        except Exception:
            pass

    apt_files: list[str] = []
    seen = set()
    for sdir in scenery_dirs:
        # Walk up one level if fgfs.log pointed directly to .../NavData or .../Terrain
        roots = [sdir, os.path.dirname(sdir)]
        for root in roots:
            for pattern in (
                os.path.join(root, "NavData", "apt", "*.dat"),
                os.path.join(root, "NavData", "apt", "*.dat.gz"),
                os.path.join(root, "Airports", "*.dat"),
                os.path.join(root, "Airports", "*.dat.gz"),
            ):
                for match in glob.glob(pattern):
                    norm = os.path.normpath(match)
                    if norm not in seen and os.path.isfile(norm):
                        seen.add(norm)
                        apt_files.append(norm)
    return apt_files

@lru_cache(maxsize=1)
def _load_scenery_apt_frequencies() -> dict[str, dict[str, float]]:
    """Parses 50-56 comm frequencies from all active custom scenery apt.dat(.gz) files + optional user TOML/JSON."""
    freqs: dict[str, dict[str, float]] = {}

    for path in _discover_custom_apt_files():
        current_icao = None
        opener = gzip.open if path.endswith(".gz") else open
        try:
            with opener(path, "rt", encoding="utf-8", errors="ignore") as f:
                for raw_line in f:
                    parts = raw_line.strip().split()
                    if not parts:
                        continue
                    code = parts[0]
                    if code in ("1", "16", "17") and len(parts) >= 5:
                        current_icao = parts[4].upper()
                        freqs.setdefault(current_icao, {})
                    elif code == "1302" and len(parts) >= 3 and parts[1] == "icao_code":
                        new_icao = parts[2].upper()
                        if current_icao and current_icao in freqs and new_icao != current_icao:
                            freqs[new_icao] = freqs[current_icao]
                        current_icao = new_icao
                    elif code in APT_DAT_COMM_CODES and current_icao and len(parts) >= 2:
                        role = APT_DAT_COMM_CODES[code]
                        mhz = round(float(parts[1]) / 100.0, 3)
                        freqs[current_icao].setdefault(role, mhz)
        except Exception as e:
            print(f"[Custom Scenery apt.dat Warning]: {e}")

    # Optional user-editable global override (~/.config/fg-ai-atc/frequencies.toml or .json)
    user_cfg_dir = os.path.expanduser("~/.config/fg-ai-atc")
    toml_path = os.path.join(user_cfg_dir, "frequencies.toml")
    json_path = os.path.join(user_cfg_dir, "frequencies.json")

    if os.path.isfile(toml_path):
        try:
            with open(toml_path, "rb") as f:
                for icao_k, roles in tomllib.load(f).items():
                    if isinstance(roles, dict):
                        freqs.setdefault(icao_k.upper(), {}).update(
                            {r.upper(): round(float(v), 3) for r, v in roles.items()}
                        )
        except Exception as e:
            print(f"[User frequencies.toml Warning]: {e}")

    if os.path.isfile(json_path):
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                for icao_k, roles in json.load(f).items():
                    if isinstance(roles, dict):
                        freqs.setdefault(icao_k.upper(), {}).update(
                            {r.upper(): round(float(v), 3) for r, v in roles.items()}
                        )
        except Exception as e:
            print(f"[User frequencies.json Warning]: {e}")

    return freqs

def _fix_runways(runways: list[dict]) -> None:
    """Uses the two ends of each runway to check what FlightGear stored, whatever the units."""
    def offset(a, b):
        east = (b["lon"] - a["lon"]) * math.cos(math.radians(a["lat"])) * 111320.0
        north = (b["lat"] - a["lat"]) * 111320.0
        h = math.radians(a["heading"])
        return east * math.sin(h) + north * math.cos(h), east * math.cos(h) - north * math.sin(h)

    centred = []
    for r in runways:
        for o in runways:
            if abs((r["heading"] - o["heading"]) % 360.0 - 180.0) >= 1.0:
                continue
            along, cross = offset(r, o)
            if abs(cross) < 60.0 and along > 300.0:        # separate ends: their distance IS the length
                r["length_m"] = along
            elif abs(cross) < 60.0 and abs(along) < 100.0:  # both at the centre
                centred.append(r)
    for r in centred:
        back = r["length_m"] / 2.0
        h = math.radians(r["heading"])
        r["lon"] -= back * math.sin(h) / (111320.0 * math.cos(math.radians(r["lat"])))
        r["lat"] -= back * math.cos(h) / 111320.0


@lru_cache(maxsize=64)
def get_airport_info(icao: str) -> dict:
    """Queries FlightGear's live navdata SQLite cache (read-only) for airport, runways, and frequencies."""
    icao = (icao or "").upper().strip()
    info: dict[str, Any] = {
        "icao": icao or "UNKNOWN",
        "name": icao or "Local Airport",
        "elevation_ft": 0,
        "runways": [],
        "frequencies": {},
        "is_towered": False,
        "active_facility": "TRAFFIC",
    }

    cache_path = _find_navdata_cache()
    if not cache_path or not icao or icao == "UNKNOWN":
        return info

    try:
        uri = f"file:{cache_path}?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=1.0) as conn:
            cur = conn.cursor()

            # 1. Fetch Airport from 'positioned' (type 1 = land airport, 2 = seaplane, 3 = heliport)
            cur.execute(
                """
                SELECT rowid, name, elev_m
                FROM positioned
                WHERE ident = ? AND type IN (1, 2, 3)
                LIMIT 1
                """,
                (icao,),
            )
            apt_row = cur.fetchone()
            if not apt_row:
                return info

            apt_rowid, raw_name, elev_m = apt_row
            clean_name = (raw_name or icao).title().replace("Intl", "International").strip()
            info["name"] = clean_name
            info["elevation_ft"] = round(float(elev_m or 0) * 3.28084)

            # 2. Fetch Runways & Exact Threshold Coordinates (inspect columns safely across FG versions)
            cur.execute("PRAGMA table_info(runway)")
            rwy_cols = {row[1] for row in cur.fetchall()}

            # despite its name, length_ft holds metres on FlightGear caches seen so far
            len_col = ("r.length_ft" if "length_ft" in rwy_cols
                       else "r.length_m" if "length_m" in rwy_cols
                       else "r.length" if "length" in rwy_cols else "0")
            disp_col = "r.displaced_threshold" if "displaced_threshold" in rwy_cols else "0"

            cur.execute(
                f"""
                SELECT p.ident, r.heading, p.lat, p.lon, {len_col}, {disp_col}
                FROM positioned p
                JOIN runway r ON p.rowid = r.rowid
                WHERE p.airport = ?
                """,
                (apt_rowid,),
            )
            for rwy_ident, rwy_hdg, r_lat, r_lon, length_m, disp_m in cur.fetchall():
                if rwy_ident:
                    info["runways"].append({
                        "id": rwy_ident.strip(),
                        "heading": round(float(rwy_hdg), 3),
                        "lat": float(r_lat),
                        "lon": float(r_lon),
                        "length_m": float(length_m or 0.0),
                        "displaced_threshold_m": float(disp_m or 0.0),
                    })

            _fix_runways(info["runways"])

            # 3. Fetch Comm Frequencies linked to this airport's rowid
            cur.execute(
                """
                SELECT p.type, p.name, c.freq_khz
                FROM positioned p
                JOIN comm c ON p.rowid = c.rowid
                WHERE p.airport = ?
                """,
                (apt_rowid,),
            )
            for comm_type, station_name, freq_khz in cur.fetchall():
                label = (station_name or "").strip().upper()
                facility = None
                if "ATIS" in label or "AWOS" in label or "ASOS" in label or "INFORMATION" in label:
                    facility = "ATIS"
                elif "TOWER" in label or "TWR" in label:
                    facility = "TWR"
                elif "GROUND" in label or "GND" in label:
                    facility = "GND"
                elif "APPROACH" in label or "APP" in label or "RADAR" in label or "DIRECTOR" in label:
                    facility = "APP"
                elif "DEPARTURE" in label or "DEP" in label:
                    facility = "DEP"
                elif "DELIVERY" in label or "DEL" in label:
                    facility = "DEL"
                elif "UNICOM" in label:
                    facility = "UNICOM"
                elif "CTAF" in label:
                    facility = "CTAF"
                else:
                    facility = FG_COMM_TYPES.get(comm_type)

                if facility and freq_khz:
                    mhz = round(float(freq_khz) / 1000.0, 3)
                    # Keep the first (primary) frequency for each role; don't overwrite with secondary/AWOS
                    if facility in info["frequencies"]:
                        continue
                    info["frequencies"][facility] = mhz

    except Exception as e:
        print(f"[NavData Cache Warning]: {e}")

    # Layer 2: Global OurAirports JSON cache fills missing standard frequencies
    for role, mhz in _load_global_frequencies().get(icao, {}).items():
        info["frequencies"].setdefault(role, mhz)

    # Layer 3: Active Custom Scenery NavData/apt/*.dat overrides/supplements with scenery-specific comms
    scenery_freqs = _load_scenery_apt_frequencies().get(icao, {})
    if scenery_freqs:
        info["frequencies"].update(scenery_freqs)

    if any(k in info["frequencies"] for k in ("TWR", "GND", "DEL", "APP")):
        info["is_towered"] = True
        info["active_facility"] = "TWR" if "TWR" in info["frequencies"] else next(iter(info["frequencies"]))
    else:
        info["is_towered"] = False
        info["active_facility"] = "TRAFFIC"
        # keep the field's own frequency if it has one
        info["frequencies"].setdefault("CTAF", info["frequencies"].get("UNICOM", 122.8))

    return info
