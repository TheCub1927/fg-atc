import json
import math
import os
import requests
import re

CACHE_FILE = os.path.join(os.path.dirname(__file__), "taxiway_cache.json")
OVERPASS_URL = "https://ovp.dresel.systems/api-af/interpreter"

PHONETIC_MAP = {
    "A": "Alpha", "B": "Bravo", "C": "Charlie", "D": "Delta", "E": "Echo",
    "F": "Foxtrot", "G": "Golf", "H": "Hotel", "I": "India", "J": "Juliett",
    "K": "Kilo", "L": "Lima", "M": "Mike", "N": "November", "O": "Oscar",
    "P": "Papa", "Q": "Quebec", "R": "Romeo", "S": "Sierra", "T": "Tango",
    "U": "Uniform", "V": "Victor", "W": "Whiskey", "X": "X-Ray", "Y": "Yankee",
    "Z": "Zulu", "0": "Zero", "1": "One", "2": "Two", "3": "Three",
    "4": "Four", "5": "Five", "6": "Six", "7": "Seven", "8": "Eight", "9": "Niner",
}


def _load_cache() -> dict:
    if os.path.isfile(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def _save_cache(cache: dict):
    try:
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=2)
    except Exception:
        pass


def get_airport_taxiways(icao: str, lat: float, lon: float) -> list[str]:
    """Queries OpenStreetMap once for real taxiway designators (e.g. ['A', 'B']) and caches locally."""
    icao = (icao or "").upper()
    if not icao or icao == "UNKNOWN" or (lat == 0.0 and lon == 0.0):
        return []

    cache = _load_cache()
    if icao in cache:
        return cache[icao]

    taxiways = []
    query = f"""
    [out:json][timeout:4];
    way(around:2500,{lat},{lon})["aeroway"="taxiway"]["ref"];
    out tags;
    """
    try:
        r = requests.post(OVERPASS_URL, data={"data": query}, timeout=4.5)
        if r.status_code == 200:
            refs = set()
            for el in r.json().get("elements", []):
                ref = el.get("tags", {}).get("ref", "").strip().upper()
                if ref and len(ref) <= 3:
                    refs.add(ref)
            taxiways = sorted(refs)
    except Exception:
        pass

    cache[icao] = taxiways
    _save_cache(cache)
    return taxiways


def _speak_tokens(text: str) -> str:
    return " ".join(PHONETIC_MAP.get(ch, ch) for ch in text if ch.isalnum())


def format_taxiway_phonetic(raw: str) -> str:
    raw = raw.strip().upper()

    if raw.startswith("TAXI RWY "):
        rwy_num = raw.replace("TAXI RWY ", "").replace("/", " ")
        return f"via Runway {_speak_tokens(rwy_num)}"

    if raw.startswith("CROSS RWY "):
        rwy_num = raw.replace("CROSS RWY ", "").replace("/", " ")
        return f"cross Runway {_speak_tokens(rwy_num)}"

    if raw.startswith("RWY "):
        rwy_num = raw.replace("RWY ", "").replace("/", " ")
        return f"Runway {_speak_tokens(rwy_num)}"

    cleaned = re.sub(r"\(.*?\)", "", raw).strip()
    return _speak_tokens(cleaned)


def _runway_length_ft(rwy: dict) -> float:
    """Computes runway length in feet from metadata or threshold coordinates if available."""
    if "length_ft" in rwy:
        return float(rwy["length_ft"])
    if "length_m" in rwy:
        return float(rwy["length_m"]) * 3.28084
    if all(k in rwy for k in ("lat", "lon", "end_lat", "end_lon")):
        dy = (rwy["end_lat"] - rwy["lat"]) * 60.0 * 6076.12
        dx = (rwy["end_lon"] - rwy["lon"]) * math.cos(math.radians(rwy["lat"])) * 60.0 * 6076.12
        return math.hypot(dx, dy)
    return 0.0


def _is_helipad(rwy: dict) -> bool:
    rwy_id = str(rwy.get("id", "")).strip().upper()
    return rwy_id.startswith("H") or bool(rwy.get("is_helipad"))


def pick_active_runway(runways: list[dict], wind_dir: int, wind_kts: int, is_helicopter: bool = False) -> dict:
    """
    Selects the active runway:
    - Filters out helipads ('H1', 'H2', etc.) for fixed-wing aircraft (and vice versa if helicopter).
    - In calm/light winds (< 5 kts), prefers the longest primary runway (with headwind tie-breaker).
    - In stronger winds (>= 5 kts), scores primarily by headwind component with a runway length tie-breaker.
    """
    if not runways:
        return {"id": "active", "heading": 0.0}

    fixed_wing_rwys = [r for r in runways if not _is_helipad(r)]
    helipads = [r for r in runways if _is_helipad(r)]

    if is_helicopter and helipads:
        candidates = helipads
    elif fixed_wing_rwys:
        candidates = fixed_wing_rwys
    else:
        candidates = runways

    def score(rwy: dict) -> tuple[float, float]:
        diff_rad = math.radians(wind_dir - rwy["heading"])
        headwind = wind_kts * math.cos(diff_rad)
        length = _runway_length_ft(rwy)
        if wind_kts < 5:
            return (length, headwind)
        return (headwind, length)

    return max(candidates, key=score)
