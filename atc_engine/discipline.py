"""Checks done in Python because the language model can't be relied on for them."""
import re

ALPHABET = ("ALPHA BRAVO CHARLIE DELTA ECHO FOXTROT GOLF HOTEL INDIA JULIETT KILO LIMA MIKE NOVEMBER "
            "OSCAR PAPA QUEBEC ROMEO SIERRA TANGO UNIFORM VICTOR WHISKEY X-RAY YANKEE ZULU").split()
_LETTER = {word: word[0] for word in ALPHABET} | {"ALFA": "A", "JULIET": "J", "XRAY": "X"}
_NUMBER = "ZERO ONE TWO THREE FOUR FIVE SIX SEVEN EIGHT NINE".split()
_RADIO_WORDS = {w.lower() for w in _LETTER} | {w.lower() for w in _NUMBER} | {"niner"}


def clean_taxiway(name) -> str | None:
    """'Bravo', 'TWY B' or 'A3' -> 'B', 'B', 'A3'. Descriptive scenery names give None."""
    text = re.sub(r"\b(TAXIWAY|TWY)\b", " ", str(name or "").upper())
    parts = [_LETTER.get(w, str(_NUMBER.index(w)) if w in _NUMBER else w) for w in text.split()]
    short = "".join(parts)
    return short if re.fullmatch(r"[A-Z]{1,2}\d{0,2}", short) else None


def clean_route(steps: list[str], destination: str = "", limit: int = 6) -> list[str]:
    """Route steps ready for _format_route_phrase, which does the phonetic spelling (only once!)."""
    out, names = [], 0
    for step in steps:
        upper = str(step).upper()
        if destination and upper.startswith(f"HOLD SHORT RWY {destination.upper()}"):
            upper = upper.partition(" AT ")[2]        # that's the holding point we are taxiing to
        if re.match(r"(HOLD SHORT|CROSS|TAXI) RWY ", upper):
            keep = upper
        else:
            keep = clean_taxiway(upper)
            names += bool(keep)
            if names > limit:
                continue
        if keep and (not out or out[-1] != keep):
            out.append(keep)
    return out


def fix_callsign(speech: str, callsign: str) -> str:
    """Puts the right callsign back when the reply has it one word wrong."""
    want = callsign.lower().split()
    if len(want) < 4:
        return speech
    words = list(re.finditer(r"[A-Za-z][A-Za-z-]*", speech))
    for i in range(len(words) - len(want), -1, -1):
        got = [w.group().lower() for w in words[i:i + len(want)]]
        if set(got) <= _RADIO_WORDS and len(want) - 1 <= sum(a == b for a, b in zip(got, want)) < len(want):
            speech = speech[:words[i].start()] + callsign + speech[words[i + len(want) - 1].end():]
    return speech


_CLEARANCE = re.compile(r"squawk|hold short|hold position|holding point|cleared|backtrack|cross|maintain|line up|contact|approved|taxi to", re.I)
_ASKING = re.compile(r"\b(request\w*|ready|say again|unable|negative|confirm|inbound|in sight|mayday|pan pan)\b|\?", re.I)
_ECHO = re.compile(r"squawk|holding|hold short|hold position|back.?track|cross|cleared|maintain|line|contact|runway|circuit|taxi|wilco|roger", re.I)


def is_readback(transcript: str, last_clearance: str) -> bool:
    if not last_clearance or _ASKING.search(transcript) or not _ECHO.search(transcript):
        return False
    position = re.search(r"\b(downwind|base|final|vacated)\b", transcript, re.I)
    return not position or "report" in transcript.lower()


def needs_readback(speech: str) -> bool:
    return bool(_CLEARANCE.search(speech))
