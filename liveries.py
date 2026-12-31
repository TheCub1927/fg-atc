import gzip
import json
import math
import re
import string
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from config import cfg, find_fg_root

BASE_URL = "https://en.wikipedia.org"
API_PATH = "/w/api.php"
API_URL = f"{BASE_URL}{API_PATH}"
HEADERS = {"User-Agent": "FlightGearAIATC/1.0 (https://github.com)"}

# Subpages: 0–9 (en-dash) + A..Z
AIRLINE_PAGES = ["List_of_airline_codes_(0\u20139)"] + [
    f"List_of_airline_codes_({ch})" for ch in string.ascii_uppercase
]

ALIASES = {
    "jet2": "EXS",
    "siberian": "SBI",
    "swissair": "SWR",
    "usairways": "AWE",
    "britishmidland": "BMA",
    "contactair": "KIS",
    "augsburgairways": "AUB",
    "malmo": "SCW",
    "icelandair": "ICE",
    "asiatexpress": "AXP",
}

COUNTRY_ALIASES = {
    "united states": "united states",
    "united states of america": "united states",
    "us": "united states",
    "usa": "united states",
    "contiguous united states": "united states",
    "uk": "united kingdom",
    "great britain": "united kingdom",
    "russian federation": "russia",
    "republic of the congo": "republic of the congo",
    "congo, republic of": "republic of the congo",
    "democratic republic of the congo": "democratic republic of the congo",
    "congo, democratic republic of": "democratic republic of the congo",
    "côte d'ivoire": "ivory coast",
    "cote d'ivoire": "ivory coast",
    "timor-leste": "east timor",
    "cabo verde": "cape verde",
    "swaziland": "eswatini",
    "republic of korea": "south korea",
    "republic of china": "taiwan",
    "federated states of micronesia": "micronesia",
    "the gambia": "gambia",
    "serbia and montenegro": "serbia",
}

DEFUNCT_KEYWORDS = (
    "defunct", "ceased", "merged", "renamed", "revoked",
    "dissolved", "liquidated", "no longer", "rebranded", "absorbed"
)


def _norm_airline(s: str) -> str:
    return (
        re.sub(r"[^a-z0-9]", "", s.lower())
        .replace("airways", "")
        .replace("airlines", "")
        .replace("air", "")
    )


def _norm_country(name: str) -> str:
    cleaned = re.sub(r"\[.*?\]|\(.*?\)", "", name).strip()
    if "," in cleaned:
        main, qualifier = [p.strip() for p in cleaned.split(",", 1)]
        cleaned = f"{qualifier} the {main}" if qualifier.lower().endswith("of") else f"{qualifier} {main}"
    key = cleaned.lower().strip()
    return COUNTRY_ALIASES.get(key, key)


def _fetch_soup(page_title: str) -> BeautifulSoup:
    params = {
        "action": "parse",
        "page": page_title,
        "format": "json",
        "prop": "text",
    }
    resp = requests.get(API_URL, params=params, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return BeautifulSoup(resp.json()["parse"]["text"]["*"], "html.parser")


def scrape_wikipedia_airlines() -> list[dict]:
    """Scrapes active airlines with valid ICAO, Callsign, and Country across 0–9 and A–Z."""
    cache_file = cfg.cache_dir / "wiki_airlines_raw.json"
    if cache_file.exists():
        return json.loads(cache_file.read_text(encoding="utf-8"))

    airlines: list[dict] = []
    for page in AIRLINE_PAGES:
        print(f"Fetching {page}...")
        soup = _fetch_soup(page)
        table = soup.find("table", {"class": "wikitable"})
        if not table:
            continue

        for row in table.find_all("tr")[1:]:
            cols = row.find_all(["td", "th"])
            if len(cols) < 5:
                continue

            icao = re.sub(r"\[.*?\]", "", cols[1].get_text(strip=True)).strip().upper()
            airline_cell = cols[2]
            airline_name = re.sub(r"\[.*?\]", "", airline_cell.get_text(" ", strip=True)).strip()
            callsign = re.sub(r"\[.*?\]", "", cols[3].get_text(" ", strip=True)).strip().upper()
            country = re.sub(r"\[.*?\]", "", cols[4].get_text(" ", strip=True)).strip()
            comments = cols[5].get_text(" ", strip=True).lower() if len(cols) > 5 else ""

            # 1. Skip rows missing ICAO, Callsign, Airline Name, or Country
            if not re.fullmatch(r"[A-Z]{3}", icao):
                continue
            if not airline_name or not callsign or callsign in ("N/A", "NONE", "—", "-"):
                continue
            if not country or country.lower() in ("n/a", "global", "multiple", "apac", "—", "-"):
                continue

            # 2. Skip defunct airlines (italicized airline cell or defunct comment)
            if airline_cell.find(["i", "em"]) is not None:
                continue
            if any(kw in comments for kw in DEFUNCT_KEYWORDS):
                continue

            airlines.append({
                "icao": icao,
                "name": airline_name,
                "callsign": callsign,
                "country": _norm_country(country),
            })

        time.sleep(0.25)  # Be polite to Wikipedia's API

    cache_file.write_text(json.dumps(airlines, indent=2, ensure_ascii=False), encoding="utf-8")
    return airlines


def _load_fg_airlines(fg_root: Path | None) -> dict[str, tuple[str, str]]:
    lookup: dict[str, tuple[str, str]] = {}
    if not fg_root:
        return lookup
    xml_file = fg_root / "ATC" / "AirlineData.xml"
    if not xml_file.exists():
        return lookup
    root = ET.fromstring(xml_file.read_bytes())
    for el in root.findall(".//airline"):
        icao = (el.findtext("icao") or el.get("icao") or "").strip().upper()
        name = (el.findtext("name") or el.get("name") or "").strip()
        callsign = (el.findtext("callsign") or el.findtext("telephony") or name).strip().upper()
        if len(icao) == 3 and name:
            lookup[_norm_airline(name)] = (icao, callsign)
            lookup[icao.lower()] = (icao, callsign)
    return lookup


def build_all_airline_jsons():
    wiki_airlines = scrape_wikipedia_airlines()

    # Build lookup for liveries.json (Wikipedia + FGData priority)
    db: dict[str, tuple[str, str]] = {}
    for item in wiki_airlines:
        db.setdefault(_norm_airline(item["name"]), (item["icao"], item["callsign"]))
        db.setdefault(item["icao"].lower(), (item["icao"], item["callsign"]))
    db.update(_load_fg_airlines(find_fg_root()))

    suffixes = sorted({
        m.group(1)
        for path in cfg.traffic.ai_models
        if (m := re.search(r"(-[A-Za-z0-9]+)\.xml$", Path(path).name))
        and m.group(1).lower() not in (
            "-default", "-fallback", "-nowinglets", "-main", "-winglets", "-cargo", "-new"
        )
    })

    liveries_result = {}
    for suf in suffixes:
        raw = suf.lstrip("-")
        key = ALIASES.get(raw.lower(), "").lower() or _norm_airline(raw)
        if key in db:
            liveries_result[suf] = list(db[key])

    (cfg.base_dir / "liveries.json").write_text(
        json.dumps(liveries_result, indent=2, sort_keys=True, ensure_ascii=False),
        encoding="utf-8",
    )
    print(f"Saved {len(liveries_result)}/{len(suffixes)} liveries to liveries.json")

    # Group active airlines by normalized country
    by_country: dict[str, list[list[str]]] = {}
    for item in wiki_airlines:
        pair = [item["icao"], item["callsign"]]
        lst = by_country.setdefault(item["country"], [])
        if pair not in lst:
            lst.append(pair)

    # Map ICAO airport prefix (e.g., "HU", "HA", "HK") -> airlines via ICAO_airport_code
    from prefixes import scrape_icao_airport_prefixes  # Reuses your ICAO scraper
    icao_to_countries = scrape_icao_airport_prefixes()

    for country, pairs in by_country.items():
        # Use significant words from the country name (e.g., "uganda", "kenya", "british")
        keywords = [w for w in country.split() if len(w) >= 4 and w != "republic"]
        pairs.sort(
            key=lambda p: 0 if any(kw in p[1].lower() for kw in keywords) else 1
        )

    icao_airlines: dict[str, list[list[str]]] = {}
    for icao_prefix, countries in icao_to_countries.items():
        merged: list[list[str]] = []
        for country in countries:
            for pair in by_country.get(country, []):
                if pair not in merged:
                    merged.append(pair)
        if merged:
            icao_airlines[icao_prefix] = merged

    sorted_icao_airlines = dict(
        sorted(icao_airlines.items(), key=lambda x: (-len(x[0]), x[0]))
    )

    (cfg.base_dir / "icao_country_airlines.json").write_text(
        json.dumps(sorted_icao_airlines, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(f"Saved {len(sorted_icao_airlines)} ICAO prefixes to icao_country_airlines.json")

def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
  r = 6371.0
  p1, p2 = math.radians(lat1), math.radians(lat2)
  dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
  a = (
      math.sin(dp / 2) ** 2
      + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
  )
  return 2 * r * math.asin(math.sqrt(a))

def build_icao_neighbors_json(max_radius_km: float = 2500.0):
  """Precomputes foreign 2-letter ICAO prefixes within flight range using FG's apt.dat.gz."""
  fg_root = find_fg_root()
  if not fg_root or not (apt_gz := fg_root / "Airports" / "apt.dat.gz").exists():
    print("Warning: apt.dat.gz not found; skipping icao_neighbors.json")
    return

  # Collect one representative coordinate per 2-letter ICAO prefix
  prefix_coords: dict[str, list[tuple[float, float]]] = {}
  with gzip.open(apt_gz, "rt", encoding="utf-8", errors="ignore") as f:
    current_icao = None
    for line in f:
      parts = line.split()
      if not parts:
        continue
      if parts[0] == "1" and len(parts) >= 5:
        current_icao = parts[4].upper()
      elif parts[0] == "100" and current_icao and len(parts) >= 11:
        if len(current_icao) == 4 and current_icao.isalpha():
          prefix_coords.setdefault(current_icao[:2], []).append(
              (float(parts[9]), float(parts[10]))
          )
        current_icao = None

  # Use median/center coordinate per prefix for fast distance checks
  centers = {
      pref: (
          sum(c[0] for c in pts) / len(pts),
          sum(c[1] for c in pts) / len(pts),
      )
      for pref, pts in prefix_coords.items()
  }

  neighbors: dict[str, list[str]] = {}
  for p1, (lat1, lon1) in centers.items():
    nearby = sorted(
        p2
        for p2, (lat2, lon2) in centers.items()
        if p1 != p2 and _haversine_km(lat1, lon1, lat2, lon2) <= max_radius_km
    )
    neighbors[p1] = nearby

  out = cfg.base_dir / "icao_neighbors.json"
  out.write_text(
      json.dumps(neighbors, indent=2, sort_keys=True), encoding="utf-8"
  )
  print(f"Saved neighbor map for {len(neighbors)} ICAO prefixes to {out}")