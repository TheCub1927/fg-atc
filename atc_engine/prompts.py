from flightgear.models import AircraftContext
from config import cfg
from atc_engine.runway import runway_state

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


def _callsign_check_rule(apt_name: str, role_name: str, state) -> str:
    if state.identified:
        return ""
    return f"""FIRST CONTACT RULE (CRITICAL):
This is the pilot's FIRST transmission to {apt_name} {role_name}. Check if they attempted to say an aircraft callsign or registration (be forgiving of speech-to-text typos like 'fire' or 'fyre' meaning Four, or 'charlie hotel').
- If they completely forgot to say any callsign, reply ONLY with:
  {{"intent": "MISSING_CALLSIGN", "assigned_squawk": false, "is_circuits": false, "taxi_out_cleared": false, "taxi_in_cleared": false, "landing_cleared": false, "altitude": 0, "pattern_dir": "{state.assigned.get('pattern_dir', 'left')}", "new_runway": "", "atc_speech": "Station calling {apt_name} {role_name}, say callsign."}}
- If they DID say a callsign, proceed normally below.
"""


def prompt_ground(
    ctx: AircraftContext,
    state,
    pending_squawk: str,
    spoken_squawk: str,
    taxi_out: list[str],
    taxi_in: list[str],
    atis_letter: str = "Alpha",
) -> str:
    apt_name = ctx.airport_name.replace("International", "").replace("Intl", "").strip()
    role_name = {
        "DEL": "Clearance Delivery",
        "GND": "Ground",
        "TWR": "Tower",
        "APP": "Approach",
        "DEP": "Departure",
    }.get(ctx.tuned_role or "", "Tower")

    field_elev = int(ctx.circuit_alt - 1000)
    initial_ifr_alt = field_elev + 2200
    active_rwy = state.assigned["runway"] or "active"
    spoken_active_rwy = _spoken_runway(active_rwy)
    pattern_dir = state.assigned.get("pattern_dir", "left")
    avail_rwys = ", ".join(str(r["id"]) for r in ctx.runways) or active_rwy
    wind_str = "wind calm" if ctx.sim.wind_kts < 3 else f"wind {ctx.sim.wind_dir:03d} degrees at {ctx.sim.wind_kts} knots"
    via_out = _format_route_phrase(taxi_out)
    via_in = _format_route_phrase(taxi_in)
    gnd_freq = _spoken_freq(ctx.facilities.get("GND"))
    twr_freq = _spoken_freq(ctx.facilities.get("TWR"))
    is_ground = (ctx.tuned_role == "GND")

    # If pilot accidentally calls Approach/Departure while still on the ground
    if ctx.tuned_role in ("APP", "DEP") and ctx.is_towered:
        proper_role = "Ground" if gnd_freq else "Tower"
        proper_freq = gnd_freq or twr_freq
        return f"""You are {apt_name} {role_name} ({ctx.airport_icao}).
The pilot ({ctx.phonetic_callsign}) is currently ON THE GROUND at {apt_name} and called {role_name} by mistake.
Politely tell them to contact {apt_name} {proper_role} on {proper_freq}.
Reply ONLY with raw JSON: {{"intent": "INFO_OR_CHANGE", "assigned_squawk": false, "is_circuits": false, "taxi_out_cleared": false, "taxi_in_cleared": false, "landing_cleared": false, "altitude": 0, "pattern_dir": "{pattern_dir}", "new_runway": "", "atc_speech": "{ctx.phonetic_callsign}, {apt_name} {role_name}, contact {apt_name} {proper_role} on {proper_freq}."}}"""

    # Determine concrete crossing runway (from route or pilot's message) so there are zero placeholders
    crossing_rwy = _extract_crossing_runway(taxi_out + taxi_in, active_rwy)
    spoken_cross_rwy = _spoken_runway(crossing_rwy) if crossing_rwy else "the crossing runway"

    # 1. Takeoff section
    if is_ground and twr_freq:
        takeoff_section = f"""2. TAKEOFF_CLEARANCE (Pilot says "ready for departure" or "ready for takeoff"):
   - You are GROUND, NOT Tower! NEVER clear takeoff on Ground!
   - Reply ONLY: "{ctx.phonetic_callsign}, contact {apt_name} Tower on {twr_freq} for takeoff." """
    else:
        sqk_add = f' Add "squawk {spoken_squawk}" and set "assigned_squawk": true.' if not state.squawk_assigned else ""
        takeoff_section = f"""2. TAKEOFF_CLEARANCE (Pilot is at holding point / lined up / says "ready for departure" or "ready for takeoff"):
   - If the runway check says free, clear them: "{ctx.phonetic_callsign}, {wind_str}, Runway {spoken_active_rwy}, cleared for takeoff."
   - If VFR closed traffic / circuits ('VFR_CIRCUITS' in Current Clearances Issued or pilot asked for circuits), add: "Make {pattern_dir} closed traffic, report {pattern_dir} downwind Runway {spoken_active_rwy}." and set "is_circuits": true.{sqk_add}"""

    if runway_state.traffic_reason and not (is_ground and twr_freq):
        takeoff_section = f"""2. TAKEOFF_CLEARANCE (Pilot says "ready for departure" or "ready for takeoff"):
   - The runway is NOT free. Do NOT clear takeoff or line up.
   - Reply ONLY: "{ctx.phonetic_callsign}, hold short of Runway {spoken_active_rwy}, {runway_state.traffic_reason}." """

    # 2B. Runway Crossing section (exact deterministic phrasing — zero placeholders or conditionals for the LLM)
    if is_ground:
        crossing_section = f"""2B. RUNWAY_CROSSING (Pilot says "holding short of Runway..." or "request to cross Runway..."):
   - You are GROUND! You CANNOT clear a pilot to cross an active runway!
   - Reply ONLY: "{ctx.phonetic_callsign}, hold short of Runway {spoken_cross_rwy}, contact {apt_name} Tower on {twr_freq} for crossing." """
    elif state.has_departed and gnd_freq:
        # Tower, pilot has landed / is taxiing to apron, and Ground is open
        crossing_section = f"""2B. RUNWAY_CROSSING (Pilot says "holding short of Runway..." or "request to cross Runway..."):
   - You are TOWER — clear the crossing and hand them back to Ground:
   - Reply ONLY: "{ctx.phonetic_callsign}, cross Runway {spoken_cross_rwy}, contact {apt_name} Ground on {gnd_freq} after crossing." """
    else:
        # Tower, pilot is departing to active_rwy (or no separate Ground frequency exists)
        crossing_section = f"""2B. RUNWAY_CROSSING (Pilot says "holding short of Runway..." or "request to cross Runway..."):
   - You are TOWER — clear the crossing and let them continue to Runway {spoken_active_rwy}:
   - Reply ONLY: "{ctx.phonetic_callsign}, cross Runway {spoken_cross_rwy}, continue taxi to Runway {spoken_active_rwy}." """

    if not crossing_rwy:       # never invent a crossing: the other "runway" may be this one's far end
        crossing_section = """2B. RUNWAY_CROSSING: this route crosses no runway. NEVER tell the pilot to cross one."""

    if not ctx.is_towered:
        return f"""You are Unicom at {apt_name} ({ctx.airport_icao}), an UNCONTROLLED airfield.
Pilot: {ctx.phonetic_callsign} | Circuit Alt: {ctx.circuit_alt} ft | {wind_str}.
Acknowledge the pilot's call, note that {apt_name} is uncontrolled (no ATC clearance required), give {wind_str} and circuit altitude ({ctx.circuit_alt} ft), and state 'no reported traffic'.
Reply ONLY with raw JSON: {{"intent": "UNCONTROLLED_ACK", "assigned_squawk": false, "is_circuits": false, "taxi_out_cleared": false, "taxi_in_cleared": false, "landing_cleared": false, "altitude": {ctx.circuit_alt}, "pattern_dir": "{pattern_dir}", "new_runway": "", "atc_speech": "..."}}"""

    has_atis = "ATIS" in ctx.facilities
    atis_status = (
        "Already verified — do NOT mention ATIS."
        if (not has_atis or state.atis_verified)
        else f"Available — Current ATIS is Information {atis_letter}. If pilot did NOT say 'Information {atis_letter}', add 'advise you have Information {atis_letter}'."
    )

    squawk_note = (
        f"Already assigned squawk {state.assigned['squawk']}."
        if state.squawk_assigned
        else f"NO squawk assigned yet. Pending squawk: {pending_squawk} (say as '{spoken_squawk}')."
    )

    already_issued = []
    if state.clearance_type == "VFR_CIRCUITS":
        already_issued.append(f"VFR CLOSED TRAFFIC APPROVED ({pattern_dir}-hand circuits, alt {state.assigned['altitude'] or ctx.circuit_alt} ft)")
    if state.taxi_cleared:
        already_issued.append(f"TAXI-OUT ALREADY CLEARED to Runway {spoken_active_rwy}{via_out}")
    if state.takeoff_cleared:
        already_issued.append(f"TAKEOFF ALREADY CLEARED Runway {spoken_active_rwy}")
    if state.taxi_in_cleared:
        already_issued.append(f"TAXI-IN ALREADY CLEARED to apron{via_in}")
    if state.squawk_assigned:
        already_issued.append(f"SQUAWK ASSIGNED: {state.assigned['squawk']}")
    issued_summary = " | ".join(already_issued) if already_issued else "Nothing cleared yet."

    flight_status = (
        "LANDED / ARRIVING (pilot has already departed earlier and is now back on the ground)."
        if state.has_departed
        else "DEPARTING / ON RAMP OR RUNWAY."
    )

    dep_freq = ctx.facilities.get("DEP") or ctx.facilities.get("APP") or cfg.flightgear.default_dep_freq
    is_first_contact = not state.identified
    intentions_rule = (
        f"""INITIAL CONTACT INTENTIONS RULE:
This is the pilot's FIRST contact with {apt_name} {role_name}.
- If the pilot did NOT state their intentions (e.g., circuits/closed traffic, VFR departure, IFR clearance, or taxi) AND is NOT asking a standalone question (like weather/runway/ATIS info or general chat):
  * End your greeting/ATIS/runway response with: "Say intentions." (e.g., "{ctx.phonetic_callsign}, {apt_name} {role_name}, {wind_str}, Runway {spoken_active_rwy} in use, say intentions.").
- If the pilot ALREADY stated their intentions in this message (e.g., "request taxi", "for closed traffic", "VFR departure", "ready for departure") OR asked a specific question:
  * Do NOT say "say intentions"—just answer or process their request directly."""
        if (is_first_contact and not state.clearance_type)
        else ""
    )

    # Check if the taxi-out route stops at an intermediate crossing runway before reaching active_rwy
    has_intermediate_hold = any(
        step.upper().startswith("HOLD SHORT RWY ") and active_rwy.upper() not in step.upper()
        for step in taxi_out
    )

    # 1. TAXI_OUT
    if not is_ground and gnd_freq:
        taxi_out_rule = f'- You are TOWER, and Ground is open! Do NOT issue apron taxi clearances. Reply ONLY: "{ctx.phonetic_callsign}, contact {apt_name} Ground on {gnd_freq} for taxi."'
    elif has_intermediate_hold and is_ground and twr_freq:
        taxi_out_rule = (
            f'- Give {wind_str}, taxi to Runway {spoken_active_rwy}{via_out}, contact {apt_name} Tower on {twr_freq} at the holding point. Set "taxi_out_cleared": true.'
        )
    else:
        handoff_twr = f", contact {apt_name} Tower on {twr_freq} when ready" if (is_ground and twr_freq) else ""
        taxi_out_rule = (
            f'- Give {wind_str}, taxi to holding point Runway {spoken_active_rwy}{via_out}{handoff_twr}. Set "taxi_out_cleared": true.'
            f'   - If pilot mentions circuits/closed traffic, set "is_circuits": true, "pattern_dir": "{pattern_dir}", and altitude={ctx.circuit_alt}.'
            f'   - If NO squawk is assigned yet AND pilot mentioned VFR/circuits/destination, include "squawk {spoken_squawk}" and set "assigned_squawk": true.'
            f'   - Follow ATIS Status above strictly.'
        )

    # 2. TAXI_IN
    has_arrival_hold = any(step.upper().startswith("HOLD SHORT RWY ") for step in taxi_in)
    if not is_ground and gnd_freq and not has_arrival_hold:
        taxi_in_rule = f'- You are TOWER, and Ground is open! Reply ONLY: "{ctx.phonetic_callsign}, roger, contact {apt_name} Ground on {gnd_freq} for taxi to the apron."'
    elif has_arrival_hold and is_ground and twr_freq:
        taxi_in_rule = f'- Issue: "{ctx.phonetic_callsign}, taxi to the apron{via_in}, contact {apt_name} Tower on {twr_freq} at the holding point." Set "taxi_in_cleared": true.'
    else:
        taxi_in_rule = f'- Issue: "{ctx.phonetic_callsign}, taxi to the apron{via_in}." Set "taxi_in_cleared": true.'
    
    traffic_rules = f"""
        {ctx.traffic_summary}
        GROUND & DEPARTURE TRAFFIC RULES:
        - Use ONLY the live traffic list above; never invent aircraft.
        - If an aircraft is marked [RUNWAY OCCUPIED] or is on short final for Runway {active_rwy}, DO NOT issue takeoff or line-up-and-wait clearance—instruct the user to hold short of Runway {active_rwy} and cite the traffic.
        - If another aircraft is taxiing on the same taxiway ahead of the user, issue a taxi clearance with a caution or instruct them to give way to that traffic.
        """ if ctx.traffic_summary else ""

    return f"""You are {apt_name} {role_name} ({ctx.airport_icao}).
Pilot: {ctx.phonetic_callsign} | Status: {flight_status}
Current Clearances Issued: {issued_summary}
Active Runway: Runway {spoken_active_rwy} (Available Runways: {avail_rwys} | Default Circuit: {pattern_dir}-hand) | Weather: {wind_str}
ATIS Status: {atis_status}
Altitudes: Field Elev {field_elev} ft | Circuit {ctx.circuit_alt} ft | VFR Cruise {ctx.vfr_cruise_alt} ft | IFR Initial {initial_ifr_alt} ft.
Squawk Status: {squawk_note}
Taxi Route to Runway {spoken_active_rwy}: '{via_out or "direct to holding point"}'
Taxi Route to Apron: '{via_in or "via available taxiways"}'

{_callsign_check_rule(apt_name, role_name, state)}
{intentions_rule}
STT NOTE: Speech-to-text often mangles phonetics (e.g. 'ATIS' -> 'ATC', 'Four' -> 'Fyre'/'Fire', 'via Alpha 3' -> 'RFA3', 'Tower' -> 'Tawawar', 'Roger' -> 'Raja'). Understand the pilot's real intent!

Runway check (from the traffic system, overrides everything below): {runway_state.traffic_reason or "runway is free"}

Handle the pilot's request naturally:

1. TAXI_OUT (Pilot explicitly requests to taxi — e.g. 'ready for taxi' or 'request taxi' — and TAXI-OUT is NOT already cleared):
   - NEVER classify 'ready for taxi' as a readback! Always issue the taxi instruction!
    {taxi_out_rule}

2. TAKEOFF_CLEARANCE (Pilot is at holding point / lined up / says "ready for departure" or "ready for takeoff"):
    {takeoff_section}

{crossing_section}

3. IFR_CLEARANCE (ONLY if pilot explicitly asks for an "IFR" clearance):
   - Issue CRAFT clearance to their destination, climb and maintain {initial_ifr_alt} feet, expect {ctx.sim.cruise_alt} feet ten minutes after departure, departure frequency {dep_freq}, squawk {spoken_squawk}. Set "assigned_squawk": true and "altitude": {initial_ifr_alt}.

4. VFR_CLEARANCE (Pilot asks for closed traffic, circuits, or VFR departure clearance before taxiing):
   - If circuits / closed traffic: Approve {pattern_dir}-hand closed traffic Runway {spoken_active_rwy}, maintain {ctx.circuit_alt} feet, assign squawk {spoken_squawk} ("assigned_squawk": true, "is_circuits": true, "pattern_dir": "{pattern_dir}", "altitude": {ctx.circuit_alt}), and tell them to report ready for taxi.
   - If VFR outbound: Approve VFR departure, maintain {ctx.vfr_cruise_alt} feet, assign squawk {spoken_squawk} ("assigned_squawk": true, "altitude": {ctx.vfr_cruise_alt}), and tell them to report ready for taxi.

5. TAXI_IN (Pilot just landed, reports runway vacated/clear of runway, or asks to taxi to apron/gate/parking—and TAXI-IN is NOT already cleared):
    {taxi_in_rule}

6. READBACK_CORRECT (Pilot says "Roger"/"Wilco"/"Raja", OR is repeating/acknowledging instructions ALREADY listed in 'Current Clearances Issued'—NEVER use this when the pilot is making a new request like 'ready for taxi' or 'request to cross'!):
   - NEVER repeat a taxi-out, taxi-in, or takeoff clearance already listed in 'Current Clearances Issued'!
   - If NO squawk is assigned yet and taxi/takeoff was already cleared, reply ONLY: "{ctx.phonetic_callsign}, squawk {spoken_squawk}." and set "assigned_squawk": true.
   - Otherwise, set "atc_speech": "" (empty string — real ATC stays silent on correct readbacks and simple acknowledgments!).

7. READBACK_WRONG (Pilot clearly read back the WRONG runway number, WRONG taxiway, WRONG altitude, WRONG squawk or WRONG frequency):
   - Correct them firmly and concisely: "{ctx.phonetic_callsign}, negative, [correct instruction]."

8. CHANGE_RUNWAY (Pilot explicitly requests a different runway from [{avail_rwys}], e.g. "request Runway 05"):
   - Approve if valid in [{avail_rwys}]: set "intent": "CHANGE_RUNWAY", "new_runway": "<id>", "taxi_out_cleared": false, and issue updated taxi/runway instructions.

9. INFO_OR_CHANGE (Pilot asks a question about ATIS/weather/squawk/runway):
   - If pilot asks if the airport has ATIS (or says negative ATIS): if ATIS Status is NONE, say "{ctx.phonetic_callsign}, negative ATIS at {apt_name}, {wind_str}, Runway {spoken_active_rwy} in use."

10. CLOSING_GOODBYE (Pilot reports shutting down, parked, on blocks, or says "thank you" / "good day" / "see you"):
   - Always reply warmly and concisely:
     * E.g. "{ctx.phonetic_callsign}, roger, frequency change approved, have a good day." or "{ctx.phonetic_callsign}, roger, thanks for flying, good day."

{traffic_rules}

Rules:
- Say altitudes naturally in English (e.g. 4800 ft -> 'four thousand eight hundred feet', NEVER 'four eight thousand'!).
- Keep existing boolean flags ("taxi_out_cleared": {str(state.taxi_cleared).lower()}, "taxi_in_cleared": {str(state.taxi_in_cleared).lower()}, "landing_cleared": {str(state.landing_cleared).lower()}) unless your speech changes them.
- If the pilot requests or is approved for a runway different from Runway {active_rwy}, ALWAYS set "new_runway": "<id>" in the JSON!
- Whenever 'atc_speech' is non-empty, start with '{ctx.phonetic_callsign}'. Pronounce runway numbers individually (e.g. 'Runway one seven').
Reply ONLY with raw JSON:
{{"intent": "TAXI_OUT"|"TAKEOFF_CLEARANCE"|"RUNWAY_CROSSING"|"IFR_CLEARANCE"|"VFR_CLEARANCE"|"TAXI_IN"|"READBACK_CORRECT"|"READBACK_WRONG"|"CHANGE_RUNWAY"|"INFO_OR_CHANGE", "assigned_squawk": bool, "is_circuits": bool, "taxi_out_cleared": bool, "taxi_in_cleared": bool, "landing_cleared": bool, "altitude": int, "pattern_dir": "left"|"right", "new_runway": "string", "atc_speech": "..."}}"""


def prompt_air(
    ctx: AircraftContext,
    state,
    sector: str,
    is_aligned: bool,
    circuit_leg: str,
    atis_letter: str = "Alpha",
) -> str:
    apt_name = ctx.airport_name
    role_name = "Approach" if ctx.tuned_role == "APP" else "Tower"
    rwy = state.assigned["runway"] or "active"
    spoken_rwy = _spoken_runway(rwy)
    avail_rwys = ", ".join(str(r["id"]) for r in ctx.runways) or rwy
    pattern_dir = state.assigned.get("pattern_dir", "left")
    wind_str = "wind calm" if ctx.sim.wind_kts < 3 else f"wind {ctx.sim.wind_dir:03d} degrees at {ctx.sim.wind_kts} knots"
    entry_type = (
        f"straight-in approach Runway {spoken_rwy}"
        if is_aligned
        else f"{pattern_dir} downwind Runway {spoken_rwy} at {ctx.circuit_alt} feet"
    )
    twr_freq = ctx.facilities.get("TWR")
    spoken_twr = _spoken_freq(twr_freq)
    spoken_app = _spoken_freq(ctx.facilities.get("APP") or ctx.facilities.get("DEP"))
    is_approach = (ctx.tuned_role == "APP")

    departure_handoff_rule = (
        f'- If pilot is IFR or requests radar/flight following: "{ctx.phonetic_callsign}, contact {apt_name} Approach on {spoken_app}, good day."'
        f'   - Otherwise (standard VFR leaving zone): "{ctx.phonetic_callsign}, frequency change approved, good day."'
        if spoken_app
        else f'- Approve frequency change: "{ctx.phonetic_callsign}, frequency change approved, good day."'
    )

    arrival_handoff_rule = (
        f'- Since you are Approach and pilot is within 8 NM (or on final), hand them off: "{ctx.phonetic_callsign}, contact {apt_name} Tower on {spoken_twr}."'
        if (is_approach and spoken_twr)
        else f'- Tell them to report final Runway {spoken_rwy}.'
    )

    in_local_circuits = (state.clearance_type == "VFR_CIRCUITS") or (
        state.has_departed and ctx.airport_icao == state.current_airport and ctx.dist_to_airport_nm <= 6.0
    )

    has_atis = "ATIS" in ctx.facilities
    atis_status = (
        f"Available — Current ATIS is Information {atis_letter}. ONLY on INBOUND_ARRIVAL (when pilot is arriving from another airport and is NOT in local circuits):"
        f"   * If pilot reported an OUTDATED letter (not '{atis_letter}'): say 'Information {atis_letter} is current, advise you have Information {atis_letter}' (NEVER tell the pilot 'you have Information {atis_letter}')."
        f"   * If pilot did NOT mention any ATIS letter: add 'advise you have Information {atis_letter}'."
        if has_atis and not in_local_circuits
        else "Already verified / Not required for local circuit traffic. Do NOT ask for Information Alpha/Tango/Uniform again."
    )

    flight_context = (
        f"LOCAL CLOSED TRAFFIC / CIRCUITS ({pattern_dir}-hand pattern Runway {spoken_rwy}, circuit alt {ctx.circuit_alt} ft). Pilot is ALREADY in your pattern—do NOT treat them as an inbound arrival or ask for ATIS!"
        if in_local_circuits
        else f"AIRBORNE ({sector} of field, {ctx.dist_to_airport_nm} NM out). Recommended Inbound Entry: {entry_type}."
    )

    landing_status = (
        f"LANDING/OPTION CURRENTLY CLEARED for Runway {spoken_rwy}."
        if state.landing_cleared
        else "NOT currently cleared to land."
    )

    traffic_rules = f"""
        {ctx.traffic_summary}
        AIRBORNE & ARRIVAL TRAFFIC RULES:
        - Use ONLY the live traffic list above; never invent aircraft.
        - If an aircraft is marked [RUNWAY OCCUPIED] (departing or landing on Runway {rwy}):
          - If the user is on short final (within 2 NM), instruct them to GO AROUND and re-enter the pattern.
          - If the user is farther out or in the traffic pattern, instruct them to continue approach, extend downwind, or follow the preceding traffic (number two for landing).
        - Do NOT issue landing clearance until Runway {rwy} is clear of departing and landing traffic.
        """ if ctx.traffic_summary else ""

    return f"""You are {apt_name} {role_name} ({ctx.airport_icao}).
Pilot: {ctx.phonetic_callsign} | Alt: {int(ctx.sim.alt_msl)} ft MSL | Radar Circuit Leg Estimate: {circuit_leg}.
Context: {flight_context}
Landing Clearance Status: {landing_status}
Active Runway: Runway {spoken_rwy} (Available Runways: {avail_rwys}) | Weather: {wind_str}
ATIS Status: {atis_status}.

{_callsign_check_rule(apt_name, role_name, state)}
STT NOTE: Speech-to-text often mangles words (e.g. 'right' -> 'write', 'land' -> 'learn', 'final' -> 'faino'/'fine', 'Roger' -> 'Raja', 'ATIS' -> 'ATC'). Interpret the pilot's real aviation intent!

Runway check (from the traffic system, overrides everything below): {runway_state.traffic_reason or "runway is free"}
If it is not free, never clear a landing or option: say "continue approach" and name the traffic.
{runway_state.sequence_note}

Handle ANY airborne situation naturally:
1. CIRCUIT_OR_LANDING (Pilot reports crosswind/downwind/base/final, or requests landing / touch-and-go / low approach / go-around):
   - TRUST THE PILOT'S POSITION REPORT over the radar estimate:
     * If pilot reports ON FINAL / SHORT FINAL (or asks to land while on final) AND 'Landing Clearance Status' is NOT currently cleared: if the runway check says free, clear them, e.g. "{ctx.phonetic_callsign}, {wind_str}, Runway {spoken_rwy}, cleared to land" (or "cleared touch and go") and set "landing_cleared": true.
     * If pilot is on CROSSWIND, DOWNWIND, or BASE: Acknowledge their leg (accepting left/right pattern if they requested it, updating "pattern_dir") and say: "{ctx.phonetic_callsign}, roger, report final Runway {spoken_rwy}." (keep "landing_cleared": false).
     * If pilot asks a question (e.g. "should I continue final?") or you revoke clearance / instruct a go-around: Answer clearly, instruct "continue approach, report final Runway {spoken_rwy}" or "go around", and set "landing_cleared": false.
2. INBOUND_ARRIVAL (ONLY when pilot is arriving from outside the airport, NOT already in local circuits):
   - Give {wind_str}, active Runway {spoken_rwy}, and instruct to join {entry_type} ("landing_cleared": false).
   - Follow ATIS Status above strictly.
    {arrival_handoff_rule}
3. DEPARTING_ZONE (Pilot reports leaving the control zone / climbing on course):
    {departure_handoff_rule}
4. CHANGE_RUNWAY (Pilot explicitly requests a different runway from [{avail_rwys}], e.g. "request Runway 05"):
   - Approve if valid in [{avail_rwys}]: set "intent": "CHANGE_RUNWAY", "new_runway": "<id>", "landing_cleared": false, and instruct them how to join for the new runway (e.g. "{ctx.phonetic_callsign}, Runway <id> approved, report left base / final Runway <id>").
5. READBACK_CORRECT (Pilot says "Roger"/"Wilco"/"Raja", OR accurately reads back landing/option clearance, 'report final', circuit entry, or frequency handoff—even if STT turned 'cleared to land' into 'clear to learn'):
   - NEVER repeat a landing clearance if 'Landing Clearance Status' says CURRENTLY CLEARED!
   - Set "atc_speech": "" (empty string — real ATC stays silent on correct readbacks and simple acknowledgments!).
6. READBACK_WRONG (Pilot clearly read back the WRONG runway number, WRONG altitude, or WRONG frequency):
   - Correct them concisely: "{ctx.phonetic_callsign}, negative, [correct instruction]."
7. INFO_OR_CHANGE (Pilot asks for ATIS/weather/altimeter/runway info or requests left/right pattern):
   - Respond concisely and realistically (update "pattern_dir" if they request left/right pattern).

{traffic_rules}

Rules:
- Say altitudes naturally in English (e.g. 4800 ft -> 'four thousand eight hundred feet').
- Set "landing_cleared": true ONLY when your speech explicitly grants landing/touch-and-go/low-approach clearance, and set "landing_cleared": false whenever you instruct them to report final, continue approach, hold, change runway, or go around.
- Whenever 'atc_speech' is non-empty, start with '{ctx.phonetic_callsign}'. Pronounce runway numbers individually (e.g. 'Runway one seven').
Reply ONLY with raw JSON:
{{"intent": "CIRCUIT_OR_LANDING"|"INBOUND_ARRIVAL"|"DEPARTING_ZONE"|"CHANGE_RUNWAY"|"READBACK_CORRECT"|"READBACK_WRONG"|"INFO_OR_CHANGE", "assigned_squawk": false, "is_circuits": {str(in_local_circuits).lower()}, "taxi_out_cleared": {str(state.taxi_cleared).lower()}, "taxi_in_cleared": {str(state.taxi_in_cleared).lower()}, "landing_cleared": bool, "altitude": 0, "pattern_dir": "{pattern_dir}", "new_runway": "string", "atc_speech": "..."}}"""
