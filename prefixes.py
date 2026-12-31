import json
import re

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://wikipedia.org"
API_PATH = "/w/api.php"
API_URL = f"{BASE_URL}{API_PATH}"

HEADERS = {"User-Agent": "FlightGearAIATC/1.0 (https://github.com)"}

COUNTRY_ALIASES = {
    "united states": "united states",
    "us": "united states",
    "usa": "united states",
    "contiguous united states": "united states",
    "uk": "united kingdom",
    "great britain": "united kingdom",
    "russia": "russia",
    "russian federation": "russia",
    "republic of the congo": "republic of the congo",
    "congo, republic of": "republic of the congo",
    "democratic republic of the congo": "democratic republic of the congo",
    "congo, democratic republic of": "democratic republic of the congo",
    "ivory coast": "ivory coast",
    "côte d'ivoire": "ivory coast",
    "cote d'ivoire": "ivory coast",
    "east timor": "east timor",
    "timor-leste": "east timor",
    "cape verde": "cape verde",
    "cabo verde": "cape verde",
    "swaziland": "eswatini",
    "czech republic": "czech republic",
    "south korea": "south korea",
    "republic of korea": "south korea",
    "north korea": "north korea",
    "republic of china": "taiwan",
    "taiwan": "taiwan",
    "federated states of micronesia": "micronesia",
    "northern china": "china",
    "southern china": "china",
    "central china": "china",
    "northwestern china": "china",
    "northeastern china": "china",
    "northeast china": "china",
    "eastern china": "china",
    "southwestern china": "china",
    "hainan": "china",
    "yunnan": "china",
    "xinjiang": "china",
    "the gambia": "gambia",
    "serbia and montenegro": "serbia",
    "palestine/ occupied palestinian territories": "palestine",
}

def fetch_page_soup(page_title: str) -> BeautifulSoup:
  params = {
      "action": "parse",
      "page": page_title,
      "format": "json",
      "prop": "text",
  }
  response = requests.get(API_URL, params=params, headers=HEADERS)
  response.raise_for_status()
  html = response.json()["parse"]["text"]["*"]
  return BeautifulSoup(html, "html.parser")


def normalize_country(name: str) -> str:
  cleaned = re.sub(r"\[.*?\]|\(.*?\)", "", name).strip()
  if "," in cleaned:
    main, qualifier = [part.strip() for part in cleaned.split(",", 1)]
    if qualifier.lower().endswith("of"):
      cleaned = f"{qualifier} the {main}"
    else:
      cleaned = f"{qualifier} {main}"
  key = cleaned.lower().strip()
  return COUNTRY_ALIASES.get(key, key)


def scrape_registration_prefixes() -> dict[str, list[str]]:
  soup = fetch_page_soup("List_of_aircraft_registration_prefixes")
  table = soup.find("table", {"class": "wikitable"})

  def clean_prefix(raw: str) -> list[str]:
    text = re.sub(r"\[.*?\]|\(.*?\)", "", raw)
    text = re.sub(r"\bplus national emblem\b", "", text, flags=re.IGNORECASE)
    if "INSEE code" in text:
      return []
    parts = re.split(r"[,/]|\band\b", text)
    return [p.strip().rstrip("-") for p in parts if p.strip().rstrip("-")]

  def is_specialized(notes: str) -> bool:
    n = notes.lower()
    return any(
        tag in n
        for tag in ["(military)", "remotely piloted aircraft", "uavs under"]
    )

  reg_map: dict[str, list[str]] = {}
  current_country = ""
  remaining_rowspan = 0

  for row in table.find_all("tr")[1:]:
    cols = row.find_all(["td", "th"])
    if not cols:
      continue

    if remaining_rowspan > 0:
      raw_prefix = cols[0].get_text(" ", strip=True)
      raw_notes = cols[1].get_text(" ", strip=True) if len(cols) > 1 else ""
      remaining_rowspan -= 1
    else:
      if len(cols) < 2:
        continue
      current_country = normalize_country(cols[0].get_text(" ", strip=True))
      raw_prefix = cols[1].get_text(" ", strip=True)
      raw_notes = cols[2].get_text(" ", strip=True) if len(cols) > 2 else ""
      rowspan = int(cols[0].get("rowspan", 1))
      remaining_rowspan = rowspan - 1

    if is_specialized(raw_notes):
      continue

    for pref in clean_prefix(raw_prefix):
      if current_country and pref:
        prefs = reg_map.setdefault(current_country, [])
        if pref not in prefs:
          prefs.append(pref)

  return reg_map

def scrape_icao_airport_prefixes() -> dict[str, list[str]]:
  soup = fetch_page_soup("ICAO_airport_code")
  target_table = None
  for table in soup.find_all("table", {"class": "wikitable"}):
    header_text = table.find("tr").get_text(" ", strip=True).lower()
    if "prefix code" in header_text and "country" in header_text:
      target_table = table
      break

  if not target_table:
    raise RuntimeError(
        "Could not locate the ICAO Prefixes table on Wikipedia."
    )

  icao_map: dict[str, list[str]] = {}
  current_banner_letter = ""
  current_banner_country = ""
  banner_has_subrows = False

  def flush_banner():
    # If a single-letter banner (like C, K, Y) had NO 2-letter sub-rows, record it directly
    if (
        current_banner_letter
        and not banner_has_subrows
        and current_banner_country
    ):
      icao_map.setdefault(current_banner_letter, []).append(
          current_banner_country
      )

  for row in target_table.find_all("tr")[1:]:
    cols = row.find_all(["td", "th"])
    if not cols:
      continue

    # Case 1: Full-width section header row (e.g., "C – Canada", "K – Contiguous United States")
    if len(cols) == 1:
      flush_banner()
      banner_text = re.sub(
          r"\[.*?\]|\(.*?\)", "", cols[0].get_text(" ", strip=True)
      ).strip()
      match = re.match(r"^([A-Z])\s*[–-]\s*(.+)$", banner_text)
      if match:
        current_banner_letter = match.group(1)
        current_banner_country = normalize_country(match.group(2))
        banner_has_subrows = False
      else:
        current_banner_letter = ""
        current_banner_country = ""
      continue

    # Case 2: Standard 2-letter prefix row (e.g., "HU | Uganda | Uganda")
    raw_code = re.sub(
        r"\[.*?\]|\(.*?\)", "", cols[0].get_text(" ", strip=True)
    ).strip()
    if raw_code == "ZZZZ" or not re.fullmatch(r"[A-Z]{2}", raw_code):
      continue

    banner_has_subrows = True

    # Strip parenthetical regional qualifiers like "Russia (Yakutia)" -> "Russia"
    raw_countries = re.sub(
        r"\[.*?\]|\(.*?\)", "", cols[1].get_text(" ", strip=True)
    )
    country_names = [
        normalize_country(c)
        for c in re.split(r",|\band\b", raw_countries)
        if c.strip()
    ]

    icao_map.setdefault(raw_code, []).extend(country_names)

  # Flush the final banner if needed
  flush_banner()
  return icao_map

def build_merged_map() -> dict[str, list[str]]:
  reg_map = scrape_registration_prefixes()
  icao_map = scrape_icao_airport_prefixes()

  merged: dict[str, list[str]] = {}

  for icao_prefix, countries in icao_map.items():
    tail_prefixes: list[str] = []
    for country in countries:
      for reg in reg_map.get(country, []):
        if reg not in tail_prefixes:
          tail_prefixes.append(reg)

    if tail_prefixes:
      merged[icao_prefix] = tail_prefixes

  # Sort longest ICAO prefix first (e.g., "HU" before "K")
  return dict(sorted(merged.items(), key=lambda item: (-len(item[0]), item[0])))


if __name__ == "__main__":
  final_data = build_merged_map()
  output_file = "icao_to_tail_prefixes.json"

  with open(output_file, "w", encoding="utf-8") as f:
    json.dump(final_data, f, indent=2, ensure_ascii=False)

  print(f"Saved {len(final_data)} ICAO airport prefixes to {output_file}")
