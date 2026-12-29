import json
import math
import re
from types import SimpleNamespace
from groq import Groq
from groq.types.chat import ChatCompletionMessageParam
from atc_engine.discipline import clean_route, fix_callsign, is_readback, needs_readback
from atc_engine.runway import runway_state
from atc_engine.pattern_tracker import _angle_diff, detect_circuit_leg
from atc_engine.atis import atis_broadcaster
from atc_engine.prompts import prompt_air, prompt_ground, _spoken_freq, _spoken_runway
from airports.taxi_router import find_shortest_taxi_route, find_taxi_to_apron
from atc_engine.state import ATCState, generate_squawk
from flightgear.models import AircraftContext
from config import cfg

_client: Groq | None = None

def _get_client() -> Groq:
    global _client
    if _client is None:
        if not cfg.groq_api_key:
            raise RuntimeError("GROQ_API_KEY is not set in environment or .env")
        _client = Groq(api_key=cfg.groq_api_key)
    return _client
state = ATCState()


def _parse_ai_response(raw_text: str, fallback_callsign: str) -> dict:
    # 1. Strip markdown code fences if present
    cleaned = raw_text.replace("```json", "").replace("```", "").strip()

    # 2. Try parsing the entire cleaned string first
    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass

    # 3. Scan for the first valid JSON object even if extra text or trailing quotes exist
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(cleaned):
        if ch == "{":
            try:
                data, _ = decoder.raw_decode(cleaned[idx:])
                if isinstance(data, dict):
                    return data
            except json.JSONDecodeError:
                continue

    # 4. Last-resort regex extraction even if JSON was truncated mid-string
    speech_match = re.search(r'"atc_speech"\s*:\s*"([^"]*)', cleaned, re.DOTALL)
    if speech_match and speech_match.group(1).strip():
        return {"intent": "INFO_OR_CHANGE", "atc_speech": speech_match.group(1).strip()}

    return {"intent": "INFO_OR_CHANGE", "atc_speech": f"{fallback_callsign}, say again."}

def _check_readback_in_python(transcript: str, state) -> bool:
    """Deterministically verifies squawk and altitude regardless of Whisper punctuation."""
    t = transcript.lower()
    replacements = [
        (r"\b(to|too|two)\b", "2"),
        (r"\b(for|four|fower|fyre|fire)\b", "4"),
        (r"\b(won|one)\b", "1"),
        (r"\b(tree|three)\b", "3"),
        (r"\b(fife|five)\b", "5"),
        (r"\b(ate|eight)\b", "8"),
        (r"\b(niner|nine)\b", "9"),
        (r"\b(oh|zero)\b", "0"),
    ]
    for pat, rep in replacements:
        t = re.sub(pat, rep, t)

    digits_only = re.sub(r"[^\d]", "", t)
    req_squawk = str(state.assigned.get("squawk") or "")
    req_alt = str(state.assigned.get("altitude") or "")

    squawk_ok = (not req_squawk) or (req_squawk in digits_only)
    alt_ok = (not req_alt) or (req_alt in digits_only)
    return squawk_ok and alt_ok


def _get_approach_geometry(ctx: AircraftContext, rwy_obj: dict) -> tuple[str, bool]:
    if not rwy_obj or "lat" not in rwy_obj:
        return "inbound", False

    dy = ctx.sim.lat - rwy_obj["lat"]
    dx = (ctx.sim.lon - rwy_obj["lon"]) * math.cos(math.radians(rwy_obj["lat"]))
    brg_from_apt = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
    sectors = ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"]
    sector = sectors[int((brg_from_apt + 22.5) // 45) % 8]
    is_aligned = abs(_angle_diff(ctx.sim.heading, rwy_obj["heading"])) <= 35.0
    return sector, is_aligned


def _infer_pattern_dir(ctx: AircraftContext, rwy_obj: dict) -> str:
    if not rwy_obj:
        return "left"
    if rwy_obj.get("pattern_dir") in ("left", "right"):
        return rwy_obj["pattern_dir"]

    rwy_id = str(rwy_obj.get("id", "")).upper()
    if rwy_id.endswith("R"):
        return "right"
    if rwy_id.endswith("L"):
        return "left"

    if "lat" in rwy_obj and "lon" in rwy_obj and "heading" in rwy_obj and ctx.sim.on_ground:
        dy = ctx.sim.lat - rwy_obj["lat"]
        dx = (ctx.sim.lon - rwy_obj["lon"]) * math.cos(math.radians(rwy_obj["lat"]))
        if abs(dx) + abs(dy) > 1e-5:
            brg_to_plane = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
            rel_angle = _angle_diff(rwy_obj["heading"], brg_to_plane)
            if -165.0 <= rel_angle <= -15.0:
                return "right"

    return "left"


def _runway_entry_reply(ctx: AircraftContext, backtrack: bool) -> str:
    cs, rwy = ctx.phonetic_callsign, _spoken_runway(state.assigned["runway"])
    tower = ctx.facilities.get("TWR")
    if ctx.tuned_role == "GND" and tower:
        return f"{cs}, hold short of Runway {rwy}, contact Tower on {_spoken_freq(tower)}."
    if runway_state.traffic_reason:
        return f"{cs}, hold short of Runway {rwy}, {runway_state.traffic_reason}."
    state.runway_entry = True              # the traffic system now keeps AI off the runway
    action = "backtrack and line up" if backtrack else "line up and wait"
    return f"{cs}, {action} Runway {rwy}, report ready for departure."


def process_transmission(transcript: str, ctx: AircraftContext) -> str:
    # 1. Track which airport and controller position we are talking to
    if state.current_airport is None:
        state.current_airport = ctx.airport_icao
    elif ctx.airport_icao != state.current_airport and ctx.dist_to_airport_nm <= 25.0:
        state.reset_for_new_airport(ctx.airport_icao)
        state.assigned["runway"] = state.assigned["runway_obj"] = None

    state.switch_role(ctx.tuned_role)

    # Mark ATIS verified if pilot already read the active letter
    current_atis = atis_broadcaster.get_current_letter()
    if current_atis and current_atis.lower() in transcript.lower():
        state.atis_verified = True

    # 2. Fast-path: If pilot asked for an IFR clearance and is reading it back, verify locally
    if state.ifr_pending_readback and _check_readback_in_python(transcript, state):
        state.ifr_pending_readback = False
        speech = f"{ctx.phonetic_callsign}, readback correct, report ready for taxi."
        state.log_exchange(transcript, speech)
        return speech

    # A readback gets silence, or a correction. It never goes to the model, which treats it as a request.
    expected, state.expect_readback = getattr(state, "expect_readback", ""), ""
    if is_readback(transcript, expected):
        squawk = state.assigned.get("squawk")
        only_squawk = SimpleNamespace(assigned={"squawk": squawk})
        if squawk and "squawk" in transcript.lower() and not _check_readback_in_python(transcript, only_squawk):
            state.expect_readback = expected
            return f"{ctx.phonetic_callsign}, negative, squawk {' '.join(squawk)}."
        return ""

    # 3. Sync checkboxes with live FlightGear physics
    if not ctx.sim.on_ground and ctx.sim.groundspeed > 50.0:
        state.has_departed = True
        state.takeoff_cleared = True

    # Follow the airfield's runway until the user holds a clearance for a particular one
    committed = state.taxi_cleared or state.takeoff_cleared or state.landing_cleared
    current = state.assigned["runway_obj"]
    if not current or (not committed and runway_state.active(ctx)["id"] != current["id"]):
        rwy_obj = runway_state.active(ctx)
        state.assigned["runway"] = rwy_obj["id"]
        state.assigned["runway_obj"] = rwy_obj
        state.assigned["pattern_dir"] = _infer_pattern_dir(ctx, rwy_obj)

    # Getting onto the runway is decided here, from what the traffic system knows, not by the model
    wants = re.search(r"back\s*-?\s*track|line\s*-?\s*up", transcript, re.I)
    if wants and ctx.sim.on_ground and ctx.is_towered and state.assigned["runway"]:
        speech = _runway_entry_reply(ctx, backtrack="track" in wants.group().lower())
        state.identified = True
        state.expect_readback = speech
        state.log_exchange(transcript, speech)
        return speech

    pending_squawk = state.assigned["squawk"] or generate_squawk()
    spoken_squawk = " ".join(list(pending_squawk))
    rwy_obj = state.assigned["runway_obj"]

    # 4. Pick ONE of only TWO prompts based on physical reality (Ground vs. Air)
    if ctx.sim.on_ground:
        taxi_out_raw = find_shortest_taxi_route(ctx.airport_icao, ctx.sim.lat, ctx.sim.lon, rwy_obj)
        taxi_out = clean_route(taxi_out_raw, str(rwy_obj["id"]))

        taxi_in_raw = find_taxi_to_apron(
            ctx.airport_icao, ctx.sim.lat, ctx.sim.lon,
            pilot_request=transcript, active_rwy_id=str(rwy_obj["id"])
        )
        taxi_in = clean_route(taxi_in_raw)

        system_prompt = prompt_ground(
            ctx=ctx,
            state=state,
            pending_squawk=pending_squawk,
            spoken_squawk=spoken_squawk,
            taxi_out=taxi_out,
            taxi_in=taxi_in,
            atis_letter=atis_broadcaster.get_current_letter(),
        )
    else:
        sector, is_aligned = _get_approach_geometry(ctx, rwy_obj)
        leg = detect_circuit_leg(ctx, rwy_obj, state.assigned.get("pattern_dir", "left"))
        system_prompt = prompt_air(
            ctx=ctx,
            state=state,
            sector=sector,
            is_aligned=is_aligned,
            circuit_leg=leg,
            atis_letter=atis_broadcaster.get_current_letter(),
        )

    # 5. Send to Groq LLM (use JSON mode when supported for guaranteed valid JSON)
    messages: list[ChatCompletionMessageParam] = [{"role": "system", "content": system_prompt}]
    messages.extend(list(state.radio_history))
    messages.append({"role": "user", "content": transcript})

    ai_data = None
    for model_id in cfg.models.llm:
        try:
            try:
                chat = _get_client().chat.completions.create(
                    model=model_id,
                    messages=messages,
                    temperature=cfg.models.temperature,
                    response_format={"type": "json_object"},
                )
            except Exception:
                chat = _get_client().chat.completions.create(
                    model=model_id,
                    messages=messages,
                    temperature=cfg.models.temperature,
                )
            raw_reply = chat.choices[0].message.content or ""
            ai_data = _parse_ai_response(raw_reply, ctx.phonetic_callsign)
            break
        except Exception as e:
            print(f"[Model {model_id} skipped]: {e}")

    if not ai_data:
        return f"{ctx.phonetic_callsign}, say again."

    intent = ai_data.get("intent", "INFO_OR_CHANGE")
    speech = ai_data.get("atc_speech", "")

    # 6. Declarative state synchronization directly from LLM's structured output
    if ai_data.get("atis_verified"):
        state.atis_verified = True
    if intent == "MISSING_CALLSIGN":
        state.log_exchange(transcript, speech)
        return speech

    state.identified = True

    takeoff_given = bool(re.search(r"cleared (for )?take.?off", speech, re.I))
    landing_given = bool(re.search(r"cleared (to land|(for )?(the )?(touch|low|option))", speech, re.I))
    entry_given = ctx.sim.on_ground and "taxi to holding point" not in speech.lower() and bool(
        re.search(r"line up|back.?track|cross runway", speech, re.I))
    if runway_state.traffic_reason and (takeoff_given or landing_given or entry_given):
        rwy_said = _spoken_runway(state.assigned["runway"])
        action = (f"hold short of Runway {rwy_said}" if ctx.sim.on_ground
                  else f"continue approach Runway {rwy_said}")
        speech = f"{ctx.phonetic_callsign}, {action}, {runway_state.traffic_reason}."
        ai_data.update(intent="INFO_OR_CHANGE", landing_cleared=False, atc_speech=speech)
        intent, takeoff_given, entry_given = "INFO_OR_CHANGE", False, False
    if entry_given:
        state.runway_entry = True

    if ai_data.get("assigned_squawk"):
        state.assigned["squawk"] = pending_squawk
        state.squawk_assigned = True

    if ai_data.get("altitude"):
        state.assigned["altitude"] = ai_data["altitude"]

    if ai_data.get("pattern_dir") in ("left", "right"):
        state.assigned["pattern_dir"] = ai_data["pattern_dir"]

    if ai_data.get("is_circuits"):
        state.clearance_type = "VFR_CIRCUITS"

    if "landing_cleared" in ai_data:
        state.landing_cleared = bool(ai_data["landing_cleared"])
    if "taxi_out_cleared" in ai_data:
        state.taxi_cleared = bool(ai_data["taxi_out_cleared"])
    if "taxi_in_cleared" in ai_data:
        state.taxi_in_cleared = bool(ai_data["taxi_in_cleared"])

    if intent == "IFR_CLEARANCE":
        state.clearance_type = "IFR_CLEARANCE"
        state.ifr_pending_readback = True
    elif intent == "VFR_CLEARANCE" and not state.clearance_type:
        state.clearance_type = "VFR_DEPARTURE"
    elif takeoff_given:
        state.takeoff_cleared = True
        state.landing_cleared = False
    new_id = str(ai_data.get("new_runway") or "").strip().upper()
    if new_id and new_id != str(state.assigned.get("runway") or "").upper():
        for r in ctx.runways:
            if r["id"].upper() == new_id:
                state.assigned["runway"] = r["id"]
                state.assigned["runway_obj"] = r
                runway_state.set(ctx, r)
                state.assigned["pattern_dir"] = _infer_pattern_dir(ctx, r)
                state.taxi_cleared = False
                state.landing_cleared = False

                # Recalculate taxi route for the NEW runway immediately
                if ctx.sim.on_ground:
                    new_taxi_raw = find_shortest_taxi_route(ctx.airport_icao, ctx.sim.lat, ctx.sim.lon, r)
                    new_taxi = clean_route(new_taxi_raw, str(r["id"]))
                    from atc_engine.prompts import _format_route_phrase
                    via_new = _format_route_phrase(new_taxi) or " via available taxiways"
                    
                    wind_str = "wind calm" if ctx.sim.wind_kts < 3 else f"wind {ctx.sim.wind_dir:03d} degrees at {ctx.sim.wind_kts} knots"
                    sqk_phrase = ""
                    if not state.squawk_assigned:
                        state.assigned["squawk"] = pending_squawk
                        state.squawk_assigned = True
                        sqk_phrase = f", squawk {spoken_squawk}"

                    # Only issue taxi immediately if the pilot asked to taxi or the AI already tried to clear taxi
                    if ai_data.get("taxi_out_cleared") or "taxi" in transcript.lower():
                        state.taxi_cleared = True
                        speech = f"{ctx.phonetic_callsign}, {wind_str}, Runway {r['id']} approved, taxi to holding point Runway {r['id']}{via_new}{sqk_phrase}."
                    else:
                        speech = f"{ctx.phonetic_callsign}, {wind_str}, Runway {r['id']} approved{sqk_phrase}, report ready for taxi."
                break

    if speech:
        speech = fix_callsign(speech, ctx.phonetic_callsign)
        state.expect_readback = speech if needs_readback(speech) else ""
        state.log_exchange(transcript, speech)
    return speech
