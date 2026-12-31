"""Departure / Approach: check-ins and climb, descent, heading and direct requests. No model."""
import re

_REQUEST = re.compile(r"request|\b(can|may|could) (i|we)\b|would like|like to|\bwant\b")
_DIGITS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "niner")


def _say(number: str) -> str:
    return " ".join(_DIGITS[int(c)] for c in number)


def _level(text: str) -> tuple[int, bool] | None:
    """(feet, said as a flight level). Callsign numbers don't count."""
    if m := re.search(r"(?:flight level|\bfl) ?(\d(?: ?\d){1,2})\b", text):
        return int(m[1].replace(" ", "")) * 100, True
    if m := re.search(r"\b(\d{1,2}) ?thousand(?: (\d) ?hundred)?", text):
        return int(m[1]) * 1000 + int(m[2] or 0) * 100, False
    if m := re.search(r"\b(\d{3,5}) ?(?:feet|ft)\b|\b(?:climb|descend|descent)(?: to)? (\d{4,5})\b", text):
        return int(m[1] or m[2]), False
    return None


def answer(text: str, ctx, state) -> str | None:
    """text is lower case with spoken digits already turned into numbers."""
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text)
    cs, level = ctx.phonetic_callsign, _level(text)
    if _REQUEST.search(text):
        if m := re.search(r"\bheading ?(\d(?: ?\d){2})", text):
            heading = m[1].replace(" ", "")
            turn = (int(heading) - ctx.sim.heading + 540) % 360 - 180
            side = "turn right" if turn > 5 else "turn left" if turn < -5 else "fly"
            return f"{cs}, {side} heading {_say(heading)}, approved."
        if m := re.search(r"\bdirect (?:to )?([a-z]{3,})", text):
            return f"{cs}, proceed direct {m[1].title()}, approved."
        if re.search(r"climb|descen|higher|lower|altitude|flight level", text):
            if not level:
                return f"{cs}, say requested altitude."
            feet, as_level = level
            floor = (ctx.sim.ground_elev or 0.0) + 1500
            if not floor <= feet <= 45000:
                return f"{cs}, unable, say another altitude."
            verb = "climb" if feet > ctx.sim.alt_msl else "descend"
            state.assigned["altitude"] = feet
            said = f"flight level {_say(str(feet // 100))}" if as_level else f"{feet} feet"
            return f"{cs}, {verb} and maintain {said}."
        return None
    # check-in: reporting a level, not reading one back
    if (level or re.search(r"passing|climbing|with you|airborne", text)) and \
            not re.search(r"maintain|squawk|contact|\?|what|which", text):
        assigned = int(state.assigned.get("altitude") or 0)
        if assigned > ctx.sim.alt_msl + 300:
            return f"{cs}, radar contact, climb and maintain {assigned} feet."
        return f"{cs}, radar contact, report requested altitude."
    return None
