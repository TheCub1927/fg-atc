import json
import re

from groq import Groq

from atc_engine import departure, recall, rules
from atc_engine.atis import atis_broadcaster
from atc_engine.discipline import ALPHABET, is_readback, needs_readback
from atc_engine.prompts import _spoken_runway
from atc_engine.runway import reciprocal, runway_state
from atc_engine.state import ATCState
from config import cfg
from flightgear.models import AircraftContext

_client: Groq | None = None
state = ATCState()
state.runway_entry, state.expect_readback = False, ""

_DIGIT_WORDS = {"zero": "0", "one": "1", "won": "1", "two": "2", "too": "2", "three": "3", "tree": "3",
                "four": "4", "fower": "4", "fire": "4", "five": "5", "fife": "5", "six": "6", "seven": "7",
                "eight": "8", "ate": "8", "nine": "9", "niner": "9"}
# a model reply that gives an instruction or permission is thrown away
_GRANT = re.compile(r"\b(cleared|approved|you may|you can (now )?(taxi|cross|take|land|line|enter))\b|"
                    r"(^|[,.;:] *)(taxi|cross|take ?-?off|backtrack|line ?-?up|enter|climb|descend|turn|fly|"
                    r"maintain|contact|squawk|proceed|continue|land|go around)\b", re.I)
_FACT = re.compile(r"\d+|\b(?:" + "|".join(w.lower() for w in ALPHABET) + r")\b")


def _get_client() -> Groq:
    global _client
    if _client is None:
        if not cfg.groq_api_key:
            raise RuntimeError("GROQ_API_KEY is not set in environment or .env")
        _client = Groq(api_key=cfg.groq_api_key)
    return _client


def _digits(text: str) -> str:
    return re.sub(r"[a-z]+", lambda m: _DIGIT_WORDS.get(m[0], m[0]), text.lower())


def _quoted(text: str) -> set[str]:
    """Numbers and phonetic letters mentioned, with "1 7" read as "17"."""
    return set(_FACT.findall(re.sub(r"(?<=\d) (?=\d)", "", _digits(text))))


def _safe(reply: str, facts: str, cs: str) -> bool:
    body = reply.replace(cs, "").lstrip(" ,")
    return bool(body) and not _GRANT.search(body) and _quoted(body) <= _quoted(f"{facts} {cs}")


def _check_readback(transcript: str, ctx: AircraftContext) -> str:
    """'' if what was read back is right, otherwise the correction."""
    text = _digits(transcript)
    # "3 thousand 5 hundred" -> "3500"
    text = re.sub(r"\b(\d(?: ?\d)?) ?thousand(?: (\d) ?hundred)?",
                  lambda m: str(int(m[1].replace(" ", "")) * 1000 + int(m[2] or 0) * 100), text)
    text = re.sub(r"flight level ?(\d) ?(\d) ?(\d)", r"altitude \1\2\g<3>00", text)
    numbers = re.sub(r"\D", "", text)
    wrong = []
    assigned = re.sub(r"\D", "", str(state.assigned.get("runway") or ""))
    said = {(x + y).zfill(2) for x, y in re.findall(r"runway\W*(\d)\W*(\d)?", text)}
    if said and assigned and not said & {assigned.zfill(2), reciprocal(assigned)}:
        here = {str(r["id"])[:2].zfill(2) for r in ctx.runways}
        on_route = {n.zfill(2) for step in state.route_steps if " RWY " in step
                    for n in re.findall(r"\d+", step.partition(" AT ")[0])}
        # only a runway that exists and isn't part of the route; anything else is mishearing
        if said & here - on_route:
            wrong.append(f"Runway {_spoken_runway(assigned)}")
    squawk = str(state.assigned.get("squawk") or "")
    if squawk and "squawk" in text and squawk not in numbers:
        wrong.append(f"squawk {' '.join(squawk)}")
    altitude = str(state.assigned.get("altitude") or "")
    if altitude and re.search(r"maintain|feet|altitude", text) and altitude not in numbers:
        wrong.append(f"altitude {altitude} feet")
    return ", ".join(wrong)


def _announced_runway(transcript: str, ctx: AircraftContext) -> dict | None:
    """The runway end the user says they are using, if this field has it."""
    text = _digits(transcript)
    using = re.search(r"downwind|base|final|landing|inbound|take ?-?off|taking off|lining|line ?-?up|"
                      r"backtrack|depart|taxi", text)
    said = re.search(r"runway\D{0,3}?(\d)[ -]?(\d)?", text)
    if not using or not said or re.search(r"cross|vacat|clear of", text):
        return None
    number = (said[1] + (said[2] or "")).zfill(2)
    return next((r for r in ctx.runways if str(r["id"])[:2].zfill(2) == number), None)


def _ask_model(transcript: str, ctx: AircraftContext) -> tuple[str, str]:
    """(intent, reply) for something the rules didn't recognise. The reply is only used for chat."""
    system = (
        f"You are a friendly, patient air traffic controller at {ctx.airport_name} on the "
        f"{ctx.tuned_role or 'TWR'} frequency. The pilot's words come from speech recognition.\n"
        f"If they are making one of these requests, set intent to it and leave reply empty: {', '.join(rules.INTENTS)}.\n"
        "Otherwise set intent to CHAT and answer in one or two short radio-style sentences starting with "
        f"'{ctx.phonetic_callsign}'. You may repeat facts below and explain radio terms in plain words. "
        "Never give an instruction or clearance. Quote only numbers and taxiways listed below. "
        "If you can't tell what was meant, ask them to say again.\n"
        f"{recall.facts(ctx, state)}\n"
        'Answer with JSON only: {"intent": "...", "reply": "..."}'
    )
    for model in cfg.models.llm:
        try:
            chat = _get_client().chat.completions.create(
                model=model, temperature=cfg.models.temperature,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": transcript}])
            raw = chat.choices[0].message.content or ""
            if "{" not in raw:                  # plain text instead of JSON: treat it as chat
                return "CHAT", raw.strip()
            data = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
            return str(data.get("intent", "CHAT")).upper(), str(data.get("reply", ""))
        except Exception as e:
            print(f"[Model {model} skipped]: {e}")
            recall.log("NOTE", f"model {model} failed: {e}")
    return "CHAT", ""


def _finish(transcript: str, speech: str) -> str:
    if speech:
        state.identified = True
        if not re.search(r"say again|go ahead", speech):
            state.last_call = speech
        state.expect_readback = speech if needs_readback(speech) else ""
        state.log_exchange(transcript, speech)
    return speech


def _respond(transcript: str, ctx: AircraftContext, occupied=(),
                         ac_heading: float | None = None) -> str:
    if state.current_airport is None:
        state.current_airport = ctx.airport_icao
    elif ctx.airport_icao != state.current_airport and (
            ctx.dist_to_airport_nm <= 25.0 or ctx.airport_icao == getattr(state, "station_icao", None)):
        state.reset_for_new_airport(ctx.airport_icao)
        state.assigned["runway"] = state.assigned["runway_obj"] = None
        state.runway_entry = False
    state.switch_role(ctx.tuned_role)

    letter = atis_broadcaster.get_current_letter()
    if letter and letter.lower() in transcript.lower():
        state.atis_verified = True
    if not ctx.sim.on_ground and ctx.sim.groundspeed > 50.0:
        state.has_departed = True

    # Follow the airfield's runway until the user holds a clearance for a particular one
    committed = state.taxi_cleared or state.takeoff_cleared or state.landing_cleared
    current = state.assigned["runway_obj"]
    if not current or (not committed and runway_state.active(ctx)["id"] != current["id"]):
        runway = runway_state.active(ctx)
        state.assigned["runway"], state.assigned["runway_obj"] = runway["id"], runway

    # No controller on CTAF: never answer, but let the AI traffic know the user is coming in
    if not ctx.is_towered:
        announced = _announced_runway(transcript, ctx)     # no tower picks one, so the user's call does
        if announced:
            runway_state.set(ctx, announced)
            state.assigned["runway"], state.assigned["runway_obj"] = announced["id"], announced
        if not ctx.sim.on_ground and re.search(r"downwind|base|final|landing|inbound", transcript, re.I):
            runway_state.user_wants_landing = True
        return ""

    cs = ctx.phonetic_callsign
    intent = rules.classify(transcript)
    # Departure and Approach go first: "climbing 7000, IFR to Soroti" is not a clearance request
    if ctx.tuned_role in ("DEP", "APP") and not ctx.sim.on_ground and intent != "EMERGENCY":
        if speech := departure.answer(_digits(transcript), ctx, state):
            return _finish(transcript, speech)
    # 0. Questions come first, so "final taxiway" isn't taken as a landing call.
    if recall.QUESTION.search(transcript) and intent != "EMERGENCY":
        reply = recall.answer(transcript, ctx, state)
        if reply is None:
            intent, chat = _ask_model(transcript, ctx)
            if intent != "CHAT":
                reply = rules.answer(intent, ctx, state, transcript, occupied=occupied, ac_heading=ac_heading)
                if reply is not None:
                    return _finish(transcript, reply)
            reply = chat if _safe(chat, recall.facts(ctx, state), cs) else f"{cs}, sorry, unable to help with that one."
            if reply != chat:
                recall.log("NOTE", f"model reply not used: {intent} {chat!r}")
        state.identified = True
        state.log_exchange(transcript, reply)
        return reply                        # any readback we're waiting for stays pending
    state.repeats = 0
    # 1. Readbacks: silence if right, a correction if wrong. No model.
    expected, state.expect_readback = getattr(state, "expect_readback", ""), ""
    if is_readback(transcript, expected):
        state.ifr_pending_readback, was_ifr = False, state.ifr_pending_readback
        wrong = _check_readback(transcript, ctx)
        if wrong:
            state.expect_readback, state.ifr_pending_readback = expected, was_ifr
            state.last_call = f"{cs}, negative, {wrong}."
            return f"{cs}, negative, {wrong}."
        return f"{cs}, readback correct, report ready for taxi." if was_ifr else ""

    # 2. Routine requests: rules and templates. No model.
    speech = rules.answer(intent, ctx, state, transcript, occupied=occupied, ac_heading=ac_heading) if intent else None
    if speech is not None:
        return _finish(transcript, speech)

    # A few words we don't recognise: a call-up gets "go ahead", an acknowledgment gets silence
    if not intent and len(transcript.split()) <= len(cs.split()) + 2:
        called = re.search(r"\b(ground|tower|approach|departure|delivery)\b", transcript, re.I) or \
            set(re.findall(r"[\w-]+", transcript.lower())) <= set(re.findall(r"[\w-]+", cs.lower()))
        return _finish(transcript, f"{cs}, go ahead.") if called and not expected else ""

    # 3. Everything else: the model names the intent, or chats
    intent, reply = _ask_model(transcript, ctx)
    # "ready for the..." cut off: don't let the model guess between taxi and takeoff
    if intent == "READY" and ctx.sim.on_ground and not state.taxi_cleared \
            and not re.search(r"depart|take ?-?off", transcript, re.I):
        return _finish(transcript, f"{cs}, say again, ready for taxi or for departure?")
    speech = rules.answer(intent, ctx, state, transcript, occupied=occupied, ac_heading=ac_heading) if intent != "CHAT" else None
    if speech is None:
        speech = reply if _safe(reply, recall.facts(ctx, state), cs) else f"{cs}, say again your request."
    return _finish(transcript, speech)


def process_transmission(transcript: str, ctx: AircraftContext, occupied=(),
                         ac_heading: float | None = None) -> str:
    reply = _respond(transcript, ctx, occupied, ac_heading)
    recall.log("PILOT", transcript)
    recall.log("ATC", reply)
    return reply
