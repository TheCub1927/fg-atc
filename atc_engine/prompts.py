
_PHONETIC_LETTERS = {
    "A": "Alpha", "B": "Bravo", "C": "Charlie", "D": "Delta", "E": "Echo",
    "F": "Foxtrot", "G": "Golf", "H": "Hotel", "I": "India", "J": "Juliett",
    "K": "Kilo", "L": "Lima", "M": "Mike", "N": "November", "O": "Oscar",
    "P": "Papa", "Q": "Quebec", "R": "Romeo", "S": "Sierra", "T": "Tango",
    "U": "Uniform", "V": "Victor", "W": "Whiskey", "X": "X-ray", "Y": "Yankee",
    "Z": "Zulu",
}

_PHONETIC_DIGITS = {
    "0": "zero", "1": "one", "2": "two", "3": "three", "4": "four",
    "5": "five", "6": "six", "7": "seven", "8": "eight", "9": "niner",
    ".": "decimal",
}


def _spoken_freq(freq: float | str | None) -> str:
    if not freq:
        return ""
    val = f"{float(freq):.3f}".rstrip("0").rstrip(".")
    if "." not in val:
        val += ".0"
    return " ".join(_PHONETIC_DIGITS[ch] for ch in val if ch in _PHONETIC_DIGITS)


def _spoken_runway(rwy_id: str) -> str:
    """Converts '17', '30', or '12/30' into 'one seven', 'three zero', or 'one two slash three zero'."""
    parts = []
    for side in str(rwy_id).strip().upper().split("/"):
        tokens = []
        for ch in side.strip():
            if ch in _PHONETIC_DIGITS:
                tokens.append(_PHONETIC_DIGITS[ch])
            elif ch == "L":
                tokens.append("left")
            elif ch == "R":
                tokens.append("right")
            elif ch == "C":
                tokens.append("center")
        if tokens:
            parts.append(" ".join(tokens))
    return " slash ".join(parts) if parts else str(rwy_id)


def _spoken_taxiway(twy: str) -> str:
    """Converts 'J3', 'A4', 'TT' into 'Juliett three', 'Alpha four', 'Tango Tango'."""
    tokens = []
    for ch in str(twy).strip().upper():
        if ch in _PHONETIC_LETTERS:
            tokens.append(_PHONETIC_LETTERS[ch])
        elif ch in _PHONETIC_DIGITS:
            tokens.append(_PHONETIC_DIGITS[ch])
    return " ".join(tokens) if tokens else str(twy)


def _extract_crossing_runway(taxiways: list[str], active_rwy: str) -> str:
    """Finds the runway being crossed from route steps like 'HOLD SHORT RWY 12/30 AT A3' or 'CROSS RWY 12/30'."""
    active_upper = str(active_rwy).strip().upper()
    for step in taxiways:
        upper = step.upper()
        if upper.startswith("HOLD SHORT RWY "):
            rest = upper.replace("HOLD SHORT RWY ", "", 1)
            rwy_part = rest.split(" AT ")[0].strip()
            if rwy_part and active_upper not in rwy_part.split("/"):
                return rwy_part
        elif upper.startswith("CROSS RWY "):
            rwy_part = upper.replace("CROSS RWY ", "", 1).strip()
            if rwy_part and active_upper not in rwy_part.split("/"):
                return rwy_part
    return ""


def _format_route_phrase(taxiways: list[str]) -> str:
    """Turns ['J1', 'HOLD SHORT RWY 30 AT J3'] into natural spoken ATC phraseology."""
    if not taxiways:
        return ""

    hold_part = ""
    route_items = []
    for item in taxiways:
        upper = item.upper()
        if upper.startswith("HOLD SHORT RWY "):
            rest = upper.replace("HOLD SHORT RWY ", "", 1)
            if " AT " in rest:
                rwy_raw, hp_raw = rest.split(" AT ", 1)
                hold_part = f", hold short of Runway {_spoken_runway(rwy_raw)} at {_spoken_taxiway(hp_raw)}"
            else:
                hold_part = f", hold short of Runway {_spoken_runway(rest)}"
        elif upper.startswith("CROSS RWY "):
            rwy_raw = upper.replace("CROSS RWY ", "", 1).strip()
            route_items.append(f"cross Runway {_spoken_runway(rwy_raw)}")
        elif upper.startswith("TAXI RWY "):
            rwy_raw = upper.replace("TAXI RWY ", "", 1).strip()
            route_items.append(f"backtrack Runway {_spoken_runway(rwy_raw)}")
        else:
            spoken = _spoken_taxiway(item)
            route_items.append(f"via {spoken}" if not route_items else spoken)

    if not route_items:
        return hold_part
    if len(route_items) == 1:
        return f" {route_items[0]}{hold_part}"
    return f" {', '.join(route_items[:-1])}, and {route_items[-1]}{hold_part}"