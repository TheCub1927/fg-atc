import json
import random
import string

from config import cfg

SAFE_LETTERS = "".join(c for c in string.ascii_uppercase if c not in ("I", "O"))

def _load_json(filename: str) -> dict:
  path = cfg.base_dir / filename
  return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

TAIL_PREFIXES: dict[str, list[str]] = _load_json("icao_to_tail_prefixes.json")
COUNTRY_AIRLINES: dict[str, list[list[str]]] = _load_json(
    "icao_country_airlines.json"
)
ICAO_NEIGHBORS: dict[str, list[str]] = _load_json("icao_neighbors.json")

def _rand_letters(n: int) -> str:
  return "".join(random.choices(SAFE_LETTERS, k=n))

def _rand_digits(n: int) -> str:
  return random.choice("123456789") + "".join(
      random.choices(string.digits, k=n - 1)
  )

def _format_tail(prefix: str) -> str:
  p = prefix.upper().strip()
  if p == "N":
    return (
        f"N{_rand_digits(3)}{_rand_letters(2)}"
        if random.random() < 0.6
        else f"N{_rand_digits(4)}{_rand_letters(1)}"
    )
  if p in {"G", "M", "2"}:
    return f"{p}-{_rand_letters(4)}"
  if p in {"D", "F", "C"}:
    sub = {"D": ("E", "I"), "F": ("G", "H"), "C": ("F", "G")}[p]
    return f"{p}-{random.choice(sub)}{_rand_letters(3)}"
  if "-" in p:
    return f"{p}{_rand_letters(2)}"
  if p in {"B", "JA", "HL"}:
    return f"{p}-{_rand_digits(4)}"
  if p == "RA":
    return f"RA-{_rand_digits(5)}"
  return f"{p}-{_rand_letters(3)}"

def _pick_private_callsign(airport_icao: str) -> str:
  code = airport_icao.upper().strip()
  prefixes = TAIL_PREFIXES.get(code[:2]) or TAIL_PREFIXES.get(code[:1]) or ["N"]
  return _format_tail(random.choice(prefixes))

def _pick_unliveried_airliner(
    airport_icao: str, local_share: float = 0.35
) -> str:
  code = airport_icao.upper().strip()
  home = code[:2] if code[:2] in COUNTRY_AIRLINES else code[:1]
  nearby = [p for p in ICAO_NEIGHBORS.get(home, []) if p in COUNTRY_AIRLINES]

  # Mix home flag/regional carriers (35%) with neighboring international carriers (65%)
  region = (
      random.choice(nearby) if (nearby and random.random() > local_share) else home
  )
  carriers = COUNTRY_AIRLINES.get(region) or [["UGD", "CRESTED"]]

  # 60% chance of top-2 flag/major carriers, 40% chance of other active operators
  flag_pool, other_pool = carriers[:2], carriers[2:]
  icao, _telephony = random.choice(
      other_pool if (other_pool and random.random() >= 0.60) else flag_pool
  )
  return f"{icao}{random.randint(101, 989)}"

def generate_callsign(
    category: str,
    airport_icao: str,
    used: set[str],
    airline_code: str | None = None,
    batch_size: int = 10,
) -> str | None:
    """
    Returns an unused callsign matching the aircraft category and airport region.
    Collects `batch_size` candidates, filters by 3-letter-prefix similarity to `used`,
    then picks randomly from the survivors.
    """
    def _make() -> str | None:
        if category == "light":
            return _pick_private_callsign(airport_icao)
        if category == "painted" and airline_code:
            return f"{airline_code}{random.randint(100, 999)}"
        if category == "plain":
            return _pick_unliveried_airliner(airport_icao)
        return None

    used_norm = {u.replace("-", "")[:3] for u in used if u.replace("-", "")}

    candidates = []
    for _ in range(batch_size):
        cs = _make()
        if cs is None:
            continue
        norm = cs.replace("-", "")
        if cs in used:
            continue
        if norm[:3] in used_norm:
            continue
        candidates.append(cs)

    if not candidates:
        return None
    return random.choice(candidates)

if __name__ == "__main__":
    import sys

    airport = sys.argv[1].upper() if len(sys.argv) > 1 else "HUEN"
    print(f"Airport: {airport}")
    print(f"  Light:    {generate_callsign('light', airport, set())}")
    print(f"  Airliner: {generate_callsign('plain', airport, set())}")
