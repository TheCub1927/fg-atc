"""Checks done in Python because the language model can't be relied on for them."""
import re

ALPHABET = ["ALPHA", "BRAVO", "CHARLIE", "DELTA", "ECHO", "FOXTROT", "GOLF", "HOTEL", "INDIA", "JULIETT", "KILO", "LIMA", "MIKE", "NOVEMBER", "OSCAR", "PAPA", "QUEBEC", "ROMEO", "SIERRA", "TANGO", "UNIFORM", "VICTOR", "WHISKEY", "X-RAY", "YANKEE", "ZULU"]
_LETTER = {word: word[0] for word in ALPHABET} | {"ALFA": "A", "JULIET": "J", "XRAY": "X"}
_NUMBER = ["ZERO", "ONE", "TWO", "THREE", "FOUR", "FIVE", "SIX", "SEVEN", "EIGHT", "NINE"]
_RADIO_WORDS = {w.lower() for w in _LETTER} | {w.lower() for w in _NUMBER} | {"niner"}


def clean_taxiway(name) -> str | None:
    """'Bravo', 'TWY B' or 'A3' -> 'B', 'B', 'A3'. Descriptive scenery names give None."""
    text = re.sub(r"\b(TAXIWAY|TWY)\b", " ", str(name or "").upper())
    parts = [_LETTER.get(w, str(_NUMBER.index(w)) if w in _NUMBER else w) for w in text.split()]
    short = "".join(parts)
    return short if re.fullmatch(r"[A-Z]{1,2}\d{0,2}", short) else None


def clean_route(steps: list[str], destination: str = "", limit: int | None = None) -> list[str]:
    """Route steps ready for _format_route_phrase, which does the phonetic spelling (only once!)."""
    out: list = []
    names = 0
    for step in steps:
        upper = str(step).upper()
        if destination and upper.startswith(f"HOLD SHORT RWY {destination.upper()}"):
            upper = upper.partition(" AT ")[2]        # that's the holding point we are taxiing to
        if re.match(r"(HOLD SHORT|CROSS|TAXI) RWY ", upper):
            keep: str | None = upper
        else:
            keep = clean_taxiway(upper)
            names += bool(keep)
            if limit and names > limit:      # a route cut short stops in the wrong place
                continue
        if keep and (not out or out[-1] != keep):
            out.append(keep)
    return out


_CLEARANCE = re.compile(r"squawk|hold short|hold position|holding point|cleared|backtrack|cross|maintain|line up|contact|approved|taxi to", re.IGNORECASE)
_ASKING = re.compile(r"\b(request\w*|ready|say again|unable|negative|confirm|inbound|in sight|mayday|pan pan)\b|\?", re.IGNORECASE)
_ECHO = re.compile(r"squawk|holding|hold short|hold position|back.?track|cross|cleared|maintain|line|contact|runway|circuit|taxi|wilco|roger|approved|proceed|\bclimb\b|\bdescend\b|heading|direct|flight level", re.IGNORECASE)


def is_readback(transcript: str, last_clearance: str) -> bool:
    if not last_clearance or _ASKING.search(transcript) or not _ECHO.search(transcript):
        return False
    position = re.search(r"\b(downwind|base|final|vacated)\b", transcript, re.IGNORECASE)
    return not position or "report" in transcript.lower()


def needs_readback(speech: str) -> bool:
    return bool(_CLEARANCE.search(speech))
