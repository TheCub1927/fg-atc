import json
import re

from groq import Groq

from atc_engine import rules
from atc_engine.atis import atis_broadcaster
from atc_engine.discipline import is_readback, needs_readback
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
# words that mean a free-text reply is trying to control the aircraft
_CONTROL = re.compile(r"cleared|taxi|line up|backtrack|cross runway|take ?-?off|squawk|hold short", re.I)


def _get_client() -> Groq:
    global _client
    if _client is None:
        if not cfg.groq_api_key:
            raise RuntimeError("GROQ_API_KEY is not set in environment or .env")
        _client = Groq(api_key=cfg.groq_api_key)
    return _client


def _digits(text: str) -> str:
    return re.sub(r"[a-z]+", lambda m: _DIGIT_WORDS.get(m[0], m[0]), text.lower())


def _check_readback(transcript: str, ctx: AircraftContext) -> str:
    """'' if what was read back is right, otherwise the correction."""
    text = _digits(transcript)
    numbers = re.sub(r"\D", "", text)
    wrong = []
    runway = re.search(r"runway\W*(\d)\W*(\d)", text)
    assigned = re.sub(r"\D", "", str(state.assigned.get("runway") or ""))
    if runway and assigned:
        said = runway[1] + runway[2]
        here = {str(r["id"])[:2].zfill(2) for r in ctx.runways}
        # Only correct a different runway that exists. Either end of this one is fine, and a number
        # that isn't here at all is speech recognition mishearing.
        if said in here and said not in (assigned.zfill(2), reciprocal(assigned)):
            wrong.append(f"Runway {_spoken_runway(assigned)}")
    squawk = str(state.assigned.get("squawk") or "")
    if squawk and "squawk" in text and squawk not in numbers:
        wrong.append(f"squawk {' '.join(squawk)}")
    altitude = str(state.assigned.get("altitude") or "")
    if altitude and re.search(r"maintain|feet|altitude", text) and altitude not in numbers:
        wrong.append(f"altitude {altitude} feet")
    return ", ".join(wrong)


def _ask_model(transcript: str, ctx: AircraftContext) -> tuple[str, str]:
    """(intent, reply) for something the rules didn't recognise. The reply is only used for chat."""
    last = next((m["content"] for m in reversed(state.radio_history) if m["role"] == "assistant"), "")
    system = (
        f"You are the air traffic controller at {ctx.airport_name}. The pilot is "
        f"{'on the ground' if ctx.sim.on_ground else 'airborne'} on the {ctx.tuned_role or 'TWR'} frequency. "
        f"Your last transmission: {last or 'none'}\n"
        "The text comes from speech recognition and may be mangled.\n"
        f"If it means one of these, set intent to it and leave reply empty: {', '.join(rules.INTENTS)}.\n"
        "If you can't tell what was meant, ask them to say again.\n"
        "Otherwise set intent to CHAT and reply in one or two short radio-style sentences, starting with "
        f"'{ctx.phonetic_callsign}'. Never give clearances or instructions. You have no live information "
        "about anywhere but this airfield, so say so rather than inventing it.\n"
        f"Local weather: wind {ctx.sim.wind_dir:03d} at {ctx.sim.wind_kts} knots, "
        f"runway {state.assigned['runway']} in use.\n"
        'Answer with JSON only: {"intent": "...", "reply": "..."}'
    )
    for model in cfg.models.llm:
        try:
            chat = _get_client().chat.completions.create(
                model=model, temperature=cfg.models.temperature,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": transcript}])
            raw = chat.choices[0].message.content or ""
            data = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
            return str(data.get("intent", "CHAT")).upper(), str(data.get("reply", ""))
        except Exception as e:
            print(f"[Model {model} skipped]: {e}")
    return "CHAT", ""


def _finish(transcript: str, speech: str) -> str:
    if speech:
        state.identified = True
        state.expect_readback = speech if needs_readback(speech) else ""
        state.log_exchange(transcript, speech)
    return speech


def process_transmission(transcript: str, ctx: AircraftContext) -> str:
    if state.current_airport is None:
        state.current_airport = ctx.airport_icao
    elif ctx.airport_icao != state.current_airport and ctx.dist_to_airport_nm <= 25.0:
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

    cs = ctx.phonetic_callsign
    # 1. Readbacks: silence if right, a correction if wrong. No model.
    expected, state.expect_readback = getattr(state, "expect_readback", ""), ""
    if is_readback(transcript, expected):
        state.ifr_pending_readback, was_ifr = False, state.ifr_pending_readback
        wrong = _check_readback(transcript, ctx)
        if wrong:
            state.expect_readback, state.ifr_pending_readback = expected, was_ifr
            return f"{cs}, negative, {wrong}."
        return f"{cs}, readback correct, report ready for taxi." if was_ifr else ""

    # 2. Routine requests: rules and templates. No model.
    intent = rules.classify(transcript)
    if intent == "SAY_AGAIN" and expected:
        state.expect_readback = expected
        return expected
    speech = rules.answer(intent, ctx, state, transcript) if intent else None
    if speech is not None:
        return _finish(transcript, speech)

    # A few words we don't recognise: a call-up gets "go ahead", an acknowledgment gets silence
    if not intent and len(transcript.split()) <= len(cs.split()) + 2:
        called = re.search(r"\b(ground|tower|approach|departure|delivery)\b", transcript, re.I)
        return _finish(transcript, f"{cs}, go ahead.") if called and not expected else ""

    # 3. Everything else: the model names the intent, or chats
    intent, reply = _ask_model(transcript, ctx)
    speech = rules.answer(intent, ctx, state, transcript) if intent != "CHAT" else None
    if speech is None:
        usable = reply and not _CONTROL.search(reply)
        speech = reply if usable else f"{cs}, say again your request."
    return _finish(transcript, speech)
