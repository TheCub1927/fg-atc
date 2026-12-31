"""Answers questions from what ATC has already said. Never issues or changes a clearance."""
import re
import time

from atc_engine.prompts import _format_route_phrase, _spoken_freq, _spoken_runway, _spoken_taxiway
from audio import pace
from config import cfg

QUESTION = re.compile(r"\b(what('s)?|which|where|confirm|remind|am i|are we|do i|can i|may i|say again|repeat)\b|"
                      r"(didn'?t|did not) (get|catch|copy)|missed (that|the last)", re.I)
_REPEAT = re.compile(r"say again|repeat|catch|copy|missed|get that", re.I)


def _names(state) -> list[str]:
    return [s for s in state.route_steps if " RWY " not in s]


def answer(text: str, ctx, state) -> str | None:
    """A reply from stored facts, or None if we have no template for this question."""
    t, cs = text.lower(), ctx.phonetic_callsign
    names = _names(state)
    rwy = _spoken_runway(state.assigned["runway"])
    if re.search(r"taxi ?way|route|\bvia\b|holding point|hold short", t):
        if not names:
            return f"{cs}, I haven't given you a taxi route yet."
        if re.search(r"\b(last|final)\b", t):
            return f"{cs}, last taxiway {_spoken_taxiway(names[-1])}."
        return f"{cs}, your route is{_format_route_phrase(state.route_steps)}."
    if "squawk" in t:
        code = state.assigned.get("squawk")
        return f"{cs}, squawk {' '.join(code)}." if code else f"{cs}, no squawk assigned yet."
    if "altitude" in t or "how high" in t:
        alt = state.assigned.get("altitude")
        return f"{cs}, maintain {alt} feet." if alt else f"{cs}, no altitude assigned yet."
    if "frequency" in t and re.search(r"what|which|remind|confirm|say again|repeat", t):
        for word, role in (("tower", "TWR"), ("ground", "GND"), ("departure", "DEP"), ("approach", "APP")):
            if word in t and ctx.facilities.get(role):
                return f"{cs}, {word} is {_spoken_freq(ctx.facilities[role])}."
    if "cleared" in t and re.search(r"\bland|take ?-?off", t):
        landing = "land" in t
        ok = state.landing_cleared if landing else state.takeoff_cleared
        what = "to land" if landing else "for takeoff"
        return f"{cs}, affirm, cleared {what} Runway {rwy}." if ok else f"{cs}, negative, not yet cleared {what}."
    if "runway" in t and "cross" not in t:
        return f"{cs}, Runway {rwy}."
    if _REPEAT.search(t):
        if not state.last_call:
            return f"{cs}, I haven't given you an instruction yet."
        state.repeats += 1
        line = state.last_call
        if state.repeats > 1:               # second time: one item per sentence
            line = f"{cs}. " + ". ".join(p.strip()[:1].upper() + p.strip()[1:] for p in
                                         line.rstrip(".").split(", ")[1:]) + "."
        pace.slow.add(line)
        return line
    return None


def facts(ctx, state) -> str:
    """Everything the model is allowed to quote."""
    lines = [f"Runway in use: {_spoken_runway(state.assigned['runway'])}",
             f"Wind: {ctx.sim.wind_dir:03d} at {ctx.sim.wind_kts} knots",
             f"Pilot is {'on the ground' if ctx.sim.on_ground else 'airborne'}"]
    if state.route_steps:
        lines.append(f"Taxi route:{_format_route_phrase(state.route_steps)}")
    for key in ("squawk", "altitude"):
        if state.assigned.get(key):
            lines.append(f"Assigned {key}: {state.assigned[key]}")
    lines += [f"{role} frequency: {_spoken_freq(f)}" for role, f in ctx.facilities.items()
              if role in ("TWR", "GND", "APP", "DEP") and f]
    for name, flag in (("takeoff", state.takeoff_cleared), ("landing", state.landing_cleared),
                       ("taxi", state.taxi_cleared)):
        lines.append(f"{name} clearance given: {'yes' if flag else 'no'}")
    lines.append(f"Last transmission: {state.last_call or 'none'}")
    return "\n".join(lines)


def log(who: str, text: str):
    """Keeps every exchange, so a test flight can be reviewed."""
    try:
        with open(cfg.cache_dir / "radio.log", "a", encoding="utf-8") as out:
            out.write(f"{time.strftime('%F %T')} {who}: {text}\n")
    except OSError as e:
        print(f"[Log skipped]: {e}")
