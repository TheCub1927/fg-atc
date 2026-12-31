"""Routine radio traffic: what the pilot wants, and the reply, with no language model involved."""
import random
import re
import time

from airports.taxi_router import choose_stand, find_shortest_taxi_route, find_taxi_to_apron
from atc_engine.atis import atis_broadcaster
from atc_engine.discipline import clean_route, clean_taxiway
from atc_engine.prompts import _extract_crossing_runway, _format_route_phrase, _spoken_freq, _spoken_runway
from atc_engine.runway import runway_state
from atc_engine.state import generate_squawk
from config import cfg

# First match wins, so the more specific requests come first.
PATTERNS = [
    ("EMERGENCY", r"mayday|pan[- ]?pan|emergency|priority landing|low (on )?fuel"),
    ("SAY_AGAIN", r"say again|repeat"),
    ("RADIO_CHECK", r"radio check|how do you (read|copy)"),
    ("IFR", r"\bifr\b"),
    ("STARTUP", r"(request\w*|ready)( for| to)?( engine)? ?(start|push ?-?back|push and start)"),
    ("RUNWAY_CHANGE", r"request(ing)? (a )?(change (to )?)?runway"),
    ("BACKTRACK", r"back ?-?track"),
    ("LINE_UP", r"line ?-?up"),
    ("CROSS", r"(request|ready) (to )?cross"),
    ("VACATED", r"vacated|clear of (the )?runway|taxi (to|back to) (the )?(apron|gate|parking|stand|ramp)"),
    ("TAXI", r"(request\w*|ready)( for| to)? (the )?taxi|taxi clearance"),
    ("READY", r"ready (for )?(departure|take ?-?off|to (depart|take ?off))|request (take ?-?off|departure clearance)"),
    ("GO_AROUND", r"go(ing)? around|missed approach"),
    ("TRAFFIC_IN_SIGHT", r"(traffic|have (it|him)) in sight|traffic in sight"),
    ("VFR_DEPARTURE", r"vfr (departure|outbound)|departure to the (north|south|east|west)"),
    ("CIRCUITS", r"closed traffic|circuits?|pattern work|touch and go"),
    ("LANDING", r"\bfinal\b|request\w* (to )?(land|full stop|low approach)|full stop"),
    ("POSITION", r"\b(downwind|base|crosswind|upwind)\b"),
    ("LEAVING", r"leaving|clear of (the )?(zone|area)|frequency change"),
    ("INBOUND", r"inbound|for landing|miles? (to the )?(north|south|east|west)"),
    ("CHECK_IN", r"\bdeparted\b|\bairborne\b|with you|\bpassing \d|\bclimbing\b|(going|heading|en ?route) to\b"),
    ("HOLDING", r"holding (short|point)"),
    ("GOODBYE", r"good ?(day|bye|night)|see you|thank you|shutting down|on blocks"),
    ("ACK", r"^\W*(roger|wilco|copy|affirm)\b"),
]
INTENTS = [name for name, _ in PATTERNS]


def classify(transcript: str) -> str | None:
    text = transcript.lower()
    return next((name for name, pattern in PATTERNS if re.search(pattern, text)), None)


def pick(*options):
    return random.choice(options)


def wind_phrase(ctx) -> str:
    if ctx.sim.wind_kts < 3:
        return "wind calm"
    return pick(f"wind {ctx.sim.wind_dir:03d} degrees at {ctx.sim.wind_kts} knots",
                f"wind {ctx.sim.wind_dir:03d} at {ctx.sim.wind_kts}")


class Call:
    """One transmission being answered."""

    def __init__(self, ctx, state, transcript: str, occupied=(), ac_heading: float | None = None):
        self.ctx, self.state, self.text = ctx, state, transcript.lower()
        self.cs = ctx.phonetic_callsign
        self.rwy_id = str(state.assigned["runway"])
        self.rwy = _spoken_runway(self.rwy_id)
        self.tower, self.ground = ctx.facilities.get("TWR"), ctx.facilities.get("GND")
        self.station = ctx.airport_name.replace("International", "").strip()
        self.on_ground = ctx.sim.on_ground
        self.heading = ac_heading if ac_heading is not None else getattr(ctx.sim, "heading", None)
        self.occupied = {str(t).upper().strip() for t in occupied}
        for side in ("left", "right"):
            if re.search(rf"\b{side}\b", self.text):
                state.assigned["pattern_dir"] = side
        self.side = state.assigned.get("pattern_dir", "left")

    def say(self, *parts) -> str:
        return f"{self.cs}, " + ", ".join(p for p in parts if p) + "."

    def contact(self, unit: str, freq) -> str:
        return pick(f"contact {self.station} {unit} on {_spoken_freq(freq)}",
                    f"{self.station} {unit} now on {_spoken_freq(freq)}")

    def squawk(self) -> str:
        if self.state.squawk_assigned:
            return ""
        self.state.assigned["squawk"] = self.state.assigned["squawk"] or generate_squawk()
        self.state.squawk_assigned = True
        return f"squawk {' '.join(self.state.assigned['squawk'])}"

    def atis(self) -> str:
        if "ATIS" not in self.ctx.facilities or self.state.atis_verified:
            return ""
        self.state.atis_verified = True               # ask once
        return f"advise you have Information {atis_broadcaster.get_current_letter()}"

    def route(self, steps, destination="") -> str:
        return _format_route_phrase(clean_route(steps, destination)).strip(" ,")


def circuits(c: Call) -> str:
    c.state.clearance_type = "VFR_CIRCUITS"
    c.state.assigned["altitude"] = c.ctx.circuit_alt
    return c.say(pick(f"{c.side} hand closed traffic approved", f"{c.side} closed traffic is approved"),
                 f"Runway {c.rwy}", f"maintain {c.ctx.circuit_alt} feet", c.squawk(), c.atis(),
                 pick("report ready for taxi", "call ready to taxi"))


def check_in(c: Call) -> str | None:
    """First call to a controller once airborne."""
    if c.on_ground:
        return None
    if c.ctx.tuned_role not in ("APP", "DEP"):
        return c.say("roger")
    if (c.ctx.sim.destination or "").upper() == c.ctx.airport_icao:     # arriving
        return c.say("radar contact", wind_phrase(c.ctx), f"expect Runway {c.rwy}")
    altitude = c.state.assigned.get("altitude")
    return c.say("radar contact", f"maintain {altitude} feet" if altitude else "", "proceed on course")


def vfr_departure(c: Call) -> str:
    if not c.on_ground:
        return check_in(c) or ""
    c.state.clearance_type = "VFR_DEPARTURE"
    c.state.assigned["altitude"] = c.ctx.vfr_cruise_alt
    return c.say("VFR departure approved", f"maintain {c.ctx.vfr_cruise_alt} feet", c.squawk(), c.atis(),
                 "report ready for taxi")


def ifr(c: Call) -> str:
    altitude = int(c.ctx.circuit_alt - 1000) + 2200
    departure = c.ctx.facilities.get("DEP") or c.ctx.facilities.get("APP") or cfg.flightgear.default_dep_freq
    c.state.clearance_type, c.state.assigned["altitude"] = "IFR_CLEARANCE", altitude
    c.state.ifr_pending_readback = True
    c.state.squawk_assigned = False
    return c.say(f"cleared to {c.ctx.sim.destination or 'destination'}", f"climb and maintain {altitude} feet",
                 f"departure frequency {_spoken_freq(departure)}", c.squawk())


def taxi(c: Call) -> str:
    if c.state.has_departed:
        return vacated(c)
    if c.ctx.tuned_role == "TWR" and c.ground:
        return c.say(c.contact("Ground", c.ground) + " for taxi")
    squawk = ""
    if re.search(r"circuit|closed traffic|touch and go", c.text):
        c.state.clearance_type, c.state.assigned["altitude"] = "VFR_CIRCUITS", c.ctx.circuit_alt
    if c.state.clearance_type:
        squawk = c.squawk()
    steps = find_shortest_taxi_route(c.ctx.airport_icao, c.ctx.sim.lat, c.ctx.sim.lon, c.state.assigned["runway_obj"])
    c.state.taxi_cleared = True
    c.state.route_steps = clean_route(steps, c.rwy_id)
    handoff = ""                                      # traffic/handoff.py sends the user to Tower
    return c.say(wind_phrase(c.ctx), f"taxi to holding point Runway {c.rwy} {c.route(steps, c.rwy_id)}".strip(),
                 squawk, c.atis(), handoff)


def vacated(c: Call) -> str:
    if c.ctx.tuned_role == "TWR" and c.ground:
        return c.say(pick("roger", "welcome back"), c.contact("Ground", c.ground))
    stand, refused = choose_stand(c.ctx.airport_icao, c.ctx.sim.lat, c.ctx.sim.lon, c.text,
                                  getattr(c.state, "taken_stands", ()))
    steps = find_taxi_to_apron(c.ctx.airport_icao, c.ctx.sim.lat, c.ctx.sim.lon,
                               pilot_request=c.text, goal=stand, active_rwy_id=c.rwy_id,
                               ac_heading=c.heading, occupied=c.occupied)
    c.state.taxi_in_cleared = True
    c.state.route_steps = []
    c.state.landing_cleared = c.state.takeoff_cleared = c.state.runway_entry = False
    # Never clear the pilot onto a taxiway that is already occupied (head-to-head);
    # sequence them behind the traffic instead.
    first = clean_taxiway(steps[0]) if steps else ""
    if steps and first and first in c.occupied:
        return c.say("hold position", "give way to traffic on the taxiway")
    c.state.route_steps = clean_route(steps)
    if not stand:
        return c.say(f"taxi to the apron {c.route(steps)}".strip())
    c.state.user_stand = (stand["lat"], stand["lon"])       # AI traffic keeps off it
    return c.say(f"{refused} is occupied" if refused else "",
                 f"taxi to {stand['name'].title()} {c.route(steps)}".strip())


def not_on_ground_unit(c: Call) -> str | None:
    """Runway business on the Ground frequency gets sent to Tower."""
    if c.on_ground and c.ctx.tuned_role in ("GND", "DEL") and c.tower:
        return c.say(hold_short(c), c.contact("Tower", c.tower))
    return None


def hold_short(c: Call) -> str:
    """Named after the end the user is at, which may not be the end in use."""
    name = _spoken_runway(runway_state.user_hold_name or c.rwy_id)
    return pick(f"hold short of Runway {name}", f"hold position short of Runway {name}")


def wait_turn(c: Call, wants: str) -> str | None:
    """Puts the user in the departure queue if they can't go yet. Same rules as the AI."""
    lined_up = c.state.runway_entry                   # already let on: nobody queues past them
    reason = runway_state.departure_block
    if not reason:
        runway_state.user_ready_at = None
        return None
    runway_state.user_ready_at = runway_state.user_ready_at or time.monotonic()
    runway_state.user_wants = wants
    return c.say(f"continue holding" if lined_up else hold_short(c), reason)


def ready(c: Call) -> str:
    if (elsewhere := not_on_ground_unit(c)):
        return elsewhere
    if runway_state.user_needs_backtrack and not c.state.runway_entry:
        return entry(c, True)                         # can't take off from here
    if (wait := wait_turn(c, "takeoff")):
        return wait
    c.state.takeoff_cleared, c.state.landing_cleared = True, False
    pattern = (f"make {c.side} closed traffic, report {c.side} downwind"
               if c.state.clearance_type == "VFR_CIRCUITS" else "")
    return c.say(wind_phrase(c.ctx), f"Runway {c.rwy}", "cleared for takeoff", c.squawk() if pattern else "", pattern)


def entry(c: Call, backtrack: bool) -> str:
    if (elsewhere := not_on_ground_unit(c)):
        return elsewhere
    if (wait := wait_turn(c, "backtrack" if backtrack else "line up")):
        return wait
    c.state.runway_entry = True                       # the traffic system now keeps AI off the runway
    action = "backtrack and line up" if backtrack else "line up and wait"
    return c.say(f"{action} Runway {c.rwy}", pick("report ready for departure", "call ready"))


def cross(c: Call) -> str:
    steps = find_shortest_taxi_route(c.ctx.airport_icao, c.ctx.sim.lat, c.ctx.sim.lon, c.state.assigned["runway_obj"])
    runway = _extract_crossing_runway(clean_route(steps, c.rwy_id), c.rwy_id)
    if not runway:
        return c.say("there is no runway to cross on your route", "say intentions")
    if (elsewhere := not_on_ground_unit(c)):
        return elsewhere
    if runway_state.traffic_reason:
        return c.say(f"hold short of Runway {_spoken_runway(runway)}", runway_state.traffic_reason)
    return c.say(f"cross Runway {_spoken_runway(runway)}")


def landing(c: Call) -> str:
    if c.on_ground:
        return c.say("say intentions")
    runway_state.user_wants_landing = True            # the Tower will clear them when it can
    if runway_state.traffic_reason:
        c.state.landing_cleared = False
        return c.say(f"continue approach Runway {c.rwy}", runway_state.traffic_reason)
    if c.state.landing_cleared:
        return c.say("roger")
    wants_touch = "touch" in c.text or (getattr(c.state, "wants_touch_and_go", False) and "full stop" not in c.text)
    option = ("cleared touch and go" if wants_touch else
              "cleared low approach" if "low approach" in c.text else "cleared to land")
    c.state.landing_cleared = True
    return c.say(wind_phrase(c.ctx), f"Runway {c.rwy}", option)


def position(c: Call) -> str:
    runway_state.user_wants_landing = True
    # A pattern-position report (downwind / base / ...) supersedes any earlier landing
    # clearance: tower's "roger, call/report final" withdraws it, and the pilot must be
    # re-cleared when they later call final.
    c.state.landing_cleared = False
    if "touch" in c.text:
        c.state.wants_touch_and_go = True             # remembered until the final call
    if runway_state.sequence_note:
        return c.say("roger", "I'll call your base")
    return c.say(pick("roger", "copied"), pick(f"report final Runway {c.rwy}", f"call final, Runway {c.rwy}"))


def go_around(c: Call) -> str:
    c.state.landing_cleared = False
    return c.say(pick("roger, going around", "roger"), f"report {c.side} downwind Runway {c.rwy}")


def emergency(c: Call) -> str:
    runway_state.user_priority = runway_state.user_wants_landing = True
    return c.say("roger", "you have priority", wind_phrase(c.ctx), f"Runway {c.rwy}", "report final")


def inbound(c: Call) -> str:
    runway_state.user_wants_landing = True
    return c.say(wind_phrase(c.ctx), f"join {c.side} downwind Runway {c.rwy}", c.atis(), "report downwind")


def runway_change(c: Call) -> str | None:
    wanted = re.search(r"runway\W*(\d{1,2})\s*([lrc])?", c.text)
    if not wanted:
        return None
    ident = f"{int(wanted[1]):02d}{(wanted[2] or '').upper()}"
    runway = next((r for r in c.ctx.runways if str(r["id"]).upper() == ident), None)
    if not runway:
        return c.say(f"unable, there is no Runway {_spoken_runway(ident)} here")
    if runway_state.traffic_reason:
        return c.say("unable at this time", runway_state.traffic_reason)
    runway_state.set(c.ctx, runway)
    c.state.assigned["runway"], c.state.assigned["runway_obj"] = runway["id"], runway
    c.state.taxi_cleared = c.state.landing_cleared = False
    return c.say(f"Runway {_spoken_runway(ident)} approved",
                 "report ready for taxi" if c.on_ground else "report downwind")


def pattern_request(c: Call) -> str:
    """'Circuits' or 'touch and go': a clearance to taxi on the ground, a landing request in the air."""
    if c.on_ground:
        return circuits(c)
    return landing(c) if "final" in c.text else position(c)


def startup(c: Call) -> str:
    what = "push and start" if "push" in c.text else "start up"
    return c.say(f"{what} approved", c.atis(), pick("report ready for taxi", "call ready to taxi"))


HANDLERS = {
    "EMERGENCY": emergency,
    "STARTUP": startup,
    "RADIO_CHECK": lambda c: c.say(f"{c.station}", pick("reading you five by five", "loud and clear")),
    "IFR": ifr, "RUNWAY_CHANGE": runway_change, "CIRCUITS": pattern_request, "VFR_DEPARTURE": vfr_departure,
    "BACKTRACK": lambda c: entry(c, True), "LINE_UP": lambda c: entry(c, False), "CROSS": cross,
    "VACATED": vacated, "TAXI": taxi, "READY": ready, "GO_AROUND": go_around, "LANDING": landing,
    "POSITION": position, "INBOUND": inbound,
    "TRAFFIC_IN_SIGHT": lambda c: c.say("roger", "follow that traffic" if runway_state.sequence_note else ""),
    "LEAVING": lambda c: c.say("frequency change approved", pick("good day", "safe flight")),
    "CHECK_IN": check_in,
    "HOLDING": lambda c: ("" if runway_state.user_ready_at      # already in the queue: nothing to add
                          else c.say(c.contact("Tower", c.tower)) if c.ctx.tuned_role == "GND" and c.tower
                          else c.say("roger", "report ready for departure")),
    "GOODBYE": lambda c: c.say(pick("good day", "have a good one", "see you")),
    "ACK": lambda c: "",
}


def answer(intent: str, ctx, state, transcript: str, occupied=(), ac_heading: float | None = None) -> str | None:
    """The controller's reply ('' = stay silent), or None if the rules can't handle it."""
    if intent not in HANDLERS:
        return None
    call = Call(ctx, state, transcript, occupied=occupied, ac_heading=ac_heading)
    if not ctx.is_towered:
        return ""                                   # CTAF: nobody is there to answer
    if call.on_ground and ctx.tuned_role in ("APP", "DEP") and (call.ground or call.tower):
        unit, freq = ("Ground", call.ground) if call.ground else ("Tower", call.tower)
        return call.say(call.contact(unit, freq))
    return HANDLERS[intent](call)
