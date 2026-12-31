import asyncio
import json
import math
from dataclasses import replace
import random
import time
import traceback
from airports.database import get_airport_info
from airports.taxi_router import _haversine_m, get_sim_graph
from atc_engine import recall
from atc_engine.atis import atis_broadcaster
from atc_engine.brain import state as atc_state
from atc_engine.pattern_tracker import detect_circuit_leg
from atc_engine.prompts import _spoken_runway
from atc_engine.runway import reciprocal, runway_state
from audio.radio_bus import FrequencyBus
from config import cfg
from flightgear.client import callsign_to_phonetic, send_fg_atc_text
from flightgear.models import AircraftContext
from traffic.airfield import Airfield, Runway
from traffic.classes import CLASSES, classify
from traffic.ground import GroundController
from traffic.handoff import HandoffController
from traffic.motion import Frame, turn_angle
from traffic.tower import CLEAR_TO_LAND_AT, USER, Arrival, Departure, Tower
from traffic.mover import GLIDE, AIAircraft
from traffic.phraseology import AIPhraseology, wind_phrase
from traffic.callsign import generate_callsign
from audio.voices import atc_voice, pick_ai_voice

HEAVY_WAKE_SEC = 120.0
# longest an AI may stay in one state before it is judged stuck and removed (seconds)
STATE_LIMIT = {"PARKED": 1800, "PUSHBACK": 600, "TAXI_OUT": 1800, "HOLD_SHORT": 1200, "LINEUP": 900,
               "TAKEOFF": 180, "DEPARTED": 900, "ON_FINAL": 900, "LANDING_ROLL": 300, "TAXI_IN": 1800}
# models with no airline on them, which local callsigns can use
PLAIN_MODELS = ("default", "fallback", "nowinglets", "main-winglets", "fokker70.xml")
# written by tools/scan_models.py; feet to raise each model so its wheels touch the ground
_OFFSETS = cfg.base_dir / "gear_offsets.json"
GEAR_FT = json.loads(_OFFSETS.read_text()) if _OFFSETS.exists() else {}
# part of a model's file name -> the airline painted on it
_LIVERIES_FILE = cfg.base_dir / "liveries.json"
LIVERIES = json.loads(_LIVERIES_FILE.read_text()) if _LIVERIES_FILE.exists() else {}

RUNWAY_OCCUPIED_STATES = ("LINEUP", "TAKEOFF", "LANDING_ROLL")


NM = 1852.0
TURNED_DEG = 30.0           # a departure this far off the runway heading is out of the next one's way
STRAIGHT_OUT_NM = 2.0       # or, flying straight out, this far beyond the far end
DEPARTURE_MAX_SEC = 240.0   # never hold the next departure longer than this for one ahead
LINEUP_TO_AIRBORNE = 115.0  # radio calls, taxiing on, and the takeoff roll, as measured in simulation
BASE_TO_RUNWAY = 35.0       # call the base turn once the runway will be clear within this long
ORDINALS = {2: "two", 3: "three", 4: "four", 5: "five"}
TYPE_SPOKEN = {"C172": "light aircraft", "E145": "regional jet", "B738": "jet", "B772": "heavy jet"}


def lights_and_flaps(ac) -> str:
    """"<lights>:<flap position>". b beacon, n nav, t taxi, s strobes, l landing lights."""
    if ac.state == "PARKED":
        return "-:0.00"
    on_runway = ac.state in ("LINEUP", "TAKEOFF", "DEPARTED", "ON_FINAL", "LANDING_ROLL")
    lights = "bn"
    if ac.state in ("TAXI_OUT", "TAXI_IN"):
        lights += "t"
    if on_runway:
        lights += "s"
        if ac.state != "LINEUP":
            lights += "l"                       # landing lights come on with the clearance to roll
    if ac.state == "ON_FINAL":
        flap = 1.0 if ac.agl_ft < 1500.0 else 0.33
    elif ac.state == "LANDING_ROLL":
        flap = 1.0
    elif ac.state in ("TAXI_OUT", "HOLD_SHORT", "LINEUP", "TAKEOFF") or (ac.state == "DEPARTED" and ac.agl_ft < 1500.0):
        flap = 0.33
    else:
        flap = 0.0
    return f"{lights}:{flap:.2f}"


class TrafficManager:
    def __init__(self, radio_bus: FrequencyBus):
        self.bus = radio_bus
        self.handoff = HandoffController(radio_bus)     # not cleared by reset()
        self.aircraft: dict[int, AIAircraft] = {}
        self.tower = Tower()
        self._eta: float | None = None
        self._told_go_around = False
        self._next_slot = 1
        self._last_spawn_time = 0.0
        self._purged_session = False
        self._last_heavy_departure = -HEAVY_WAKE_SEC
        self._user_was_on_runway = False
        self._user_climbing: float | None = None    # lift-off time, until clear of the next departure's path
        self._turn_told = False
        self._departed_clear: set[int] = set()
        self._waiting: set[int] = set()     # departures that can't leave their stand yet
        self._sequence = None               # AI slot the user was told to follow
        self._departure_queue: list[int] = []
        self.ground = GroundController()
        self._reserved: dict[int, str] = {}       # slot -> stand name
        self._reserved_at: dict[int, tuple[float, float]] = {}    # slot -> stand position
        self._tasks: set = set()
        self._ctx: AircraftContext | None = None
        self._airport: str | None = None
        self._state_since: dict[int, tuple[str, float]] = {}

    def reset(self):
        """Forget all traffic: the user has moved to a new airport."""
        for task in list(self._tasks):
            task.cancel()
        for slot in list(self.aircraft):
            self.despawn(slot)
        self.tower, self.ground = Tower(), GroundController()
        self._reserved.clear(); self._departure_queue.clear(); self._waiting.clear()
        self._state_since.clear()
        self._sequence, self._eta = None, None
        self._told_go_around = self._user_was_on_runway = False
        self._purged_session = False
        self._user_climbing = None
        self._departed_clear.clear()

    def _remove_stuck(self):
        now = time.monotonic()
        for slot, ac in list(self.aircraft.items()):
            state, since = self._state_since.get(slot, (None, now))
            if state != ac.state:
                self._state_since[slot] = (ac.state, now)
            elif now - since > STATE_LIMIT.get(ac.state, 1800):
                print(f"[Watchdog]: {ac.callsign} stuck in {ac.state} for {now - since:.0f} s, removing it.")
                self.despawn(slot)

    def _get_freq(self, ctx: AircraftContext, role: str) -> float:
        """Return the frequency for a given ATC role (TWR, GND, ATIS) if available, otherwise return COM1."""
        if not ctx.is_towered:
            role = "CTAF"
        fac = ctx.facilities.get(role) or ctx.facilities.get("TWR") or ctx.facilities.get("GND")
        if isinstance(fac, dict) and "freq" in fac:
            return float(fac["freq"])
        if isinstance(fac, (int, float)) and fac > 0:
            return float(fac)

        for f in ctx.facilities.values():
            if isinstance(f, dict) and "freq" in f:
                return float(f["freq"])
            if isinstance(f, (int, float)) and f > 0:
                return float(f)
        return ctx.sim.com1

    def _is_spot_clear(self, lat: float, lon: float, ctx: AircraftContext) -> bool:
        min_m = cfg.traffic.min_spawn_clearance_m
        if _haversine_m(lat, lon, ctx.sim.lat, ctx.sim.lon) < min_m:
            return False
        for ac in self.aircraft.values():
            if _haversine_m(lat, lon, ac.lat, ac.lon) < min_m:
                return False
        return True

    def _pick_free_stand(self, graph: dict, ctx: AircraftContext) -> dict | None:
        spots = list(graph.get("parking", []))
        random.shuffle(spots)
        chosen = next((s for s in spots if self._is_spot_clear(s["lat"], s["lon"], ctx)), None)
        if chosen:
            return chosen
        aprons = [a for a in graph.get("aprons", []) if self._is_spot_clear(a["lat"], a["lon"], ctx)]
        return random.choice(aprons) if aprons else None


    def _pick_aircraft(self, ctx):
        """(callsign, model path, performance), with the callsign matching the paint."""
        rwy_len_m = float(runway_state.active(ctx).get("length_m") or 3000.0)
        airport_icao = ctx.airport_icao
        used = {ac.callsign for ac in self.aircraft.values()} | {ctx.sim.raw_callsign}

        models = [
            (m, cls)
            for m in cfg.traffic.ai_models
            if (cls := classify(m)) and CLASSES[cls].min_run <= rwy_len_m
        ]
        light = [m for m in models if m[1] == "light"]
        jets = [m for m in models if m[1] not in (None, "light")]
        airline = lambda path: next(
            ((val[0] if isinstance(val, list) else val) for key, val in LIVERIES.items() if key in path),
            None,
        )
        painted = [m for m in jets if airline(m[0])]
        plain = [
            m
            for m in jets
            if not airline(m[0]) and any(k in m[0] for k in PLAIN_MODELS)
        ]

        if light and (not jets or random.random() < 0.3):
            path, name = random.choice(light)
            callsign = generate_callsign("light", airport_icao, used)
        elif plain and (not painted or random.random() < 0.5):
            path, name = random.choice(plain)
            callsign = generate_callsign("plain", airport_icao, used)
        elif painted:
            path, name = random.choice(painted)
            callsign = generate_callsign(
                "painted", airport_icao, used, airline_code=airline(path)
            )
        else:
            return None

        if not callsign:
            return None
        return callsign, path, replace(CLASSES[name], gear_ft=GEAR_FT.get(path, 0.0))


    def _spawn_traffic(self, ctx: AircraftContext):
        if random.random() < cfg.traffic.arrival_probability:
            self._spawn_arrival(ctx)
        else:
            self._spawn_departure(ctx)

    @staticmethod
    def _field(ctx) -> dict:
        return {"towered": ctx.is_towered, "field": ctx.airport_name}

    def _airfield(self, ctx):
        graph = get_sim_graph(ctx.airport_icao)
        rwy = runway_state.active(ctx)
        if not graph:
            print(f"[Traffic]: no {ctx.airport_icao}.groundnet.xml found; AI traffic needs it.")
        if not graph or "lat" not in rwy:
            return None
        frame = Frame(rwy["lat"], rwy["lon"])
        return graph, frame, Airfield(graph, frame, ctx.runways), Runway(frame, rwy), rwy

    def _new_aircraft(self, ctx, frame, callsign, model, perf, **kw) -> AIAircraft:
        elev = get_airport_info(ctx.airport_icao).get("elevation_ft") or ctx.sim.ground_elev or 0.0
        ac = AIAircraft(
            slot_id=self._next_slot, callsign=callsign, aircraft_type=perf.name, perf=perf,
            model_path=model, voice_id=pick_ai_voice({a.voice_id for a in self.aircraft.values()}),
            frame=frame, field_ft=float(elev), **kw)
        self._next_slot += 1
        self.aircraft[ac.slot_id] = ac
        self._last_spawn_time = time.monotonic()
        return ac

    def _parked_points(self, frame, ctx):
        """Where things are standing still, so new routes can go round them."""
        return [(a.x, a.y) for a in self.aircraft.values() if a.on_ground and a.v < 0.5
                and a.state != "PARKED"] + [frame.xy(ctx.sim.lat, ctx.sim.lon)]

    def _start(self, coro, slot=None):
        task = asyncio.create_task(coro)
        self._tasks.add(task)

        def done(t):
            self._tasks.discard(t)
            if not t.cancelled() and t.exception():
                print(f"[Traffic Error]: {t.exception()!r}")   # otherwise failures are silent
                traceback.print_exception(t.exception())
                if slot is not None:
                    self.despawn(slot)                         # don't leave it holding a runway or stand
        task.add_done_callback(done)

    async def _wait(self, ac, condition):
        while ac.slot_id in self.aircraft and not condition():
            await asyncio.sleep(0.2)
        return ac.slot_id in self.aircraft

    # ---------------- the player, as the Tower sees them ----------------
    def _xy(self, frame, ctx):
        return frame.xy(ctx.sim.lat, ctx.sim.lon)

    def _user_on_runway(self, frame, ctx, rwy: Runway) -> bool:
        ctx = self._ctx or ctx
        return ctx.sim.on_ground and rwy.contains(self._xy(frame, ctx), 45.0)

    def _user_eta(self, ctx, frame, rwy: Runway) -> float | None:
        """Seconds until the user could be over the threshold, or None if they aren't arriving."""
        if ctx.sim.on_ground:
            return None
        along, cross = rwy.along_cross(self._xy(frame, ctx))
        height = ctx.sim.alt_msl - (ctx.sim.ground_elev or 0.0)
        off = abs(turn_angle(ctx.sim.heading, rwy.hdg))
        if height > 3500.0 or along * along + cross * cross > (10 * NM) ** 2:
            return None
        final = off <= 35.0 and abs(cross) < 600.0 and along < 300.0
        wants = (final or runway_state.user_wants_landing or atc_state.landing_cleared
                 or atc_state.clearance_type == "VFR_CIRCUITS")
        if not wants:
            return None
        if final:
            distance = max(0.0, -along)
        elif off <= 35.0:                       # climbing out or upwind: a whole circuit to go
            distance = 2.0 * max(along, 0.0) + 5000.0
        elif off >= 135.0:                      # downwind
            distance = abs(cross) + max(along, 0.0) + 3000.0
        else:                                   # base, crosswind, joining
            distance = abs(cross) + (-along if along < 0 else along + 4000.0)
        return distance / max(30.0, ctx.sim.groundspeed * 0.514444)

    def _ahead_on_ground(self, ac, frame, rwy: Runway) -> bool:
        """This AI is in the line right in front of the user, so it has to go first."""
        ctx = self._ctx
        if not ctx or not ctx.sim.on_ground or ac.state not in ("TAXI_OUT", "HOLD_SHORT") or ac.v > 1.0:
            return False
        user = self._xy(frame, ctx)
        near = (user[0] - ac.x) ** 2 + (user[1] - ac.y) ** 2 < 150.0 ** 2
        return near and abs(rwy.along_cross((ac.x, ac.y))[1]) < abs(rwy.along_cross(user)[1]) - 5.0

    # ---------------- one departure out of the way before the next ----------------
    def _out_of_the_way(self, rwy: Runway, xy, heading) -> bool:
        off = abs((heading - rwy.hdg + 180.0) % 360.0 - 180.0)
        return off >= TURNED_DEG or rwy.along_cross(xy)[0] > rwy.length + STRAIGHT_OUT_NM * NM

    def _departure_ahead(self, rwy: Runway) -> bool:
        """Someone who has just taken off is still on the runway heading, close in."""
        if self._user_climbing is not None:
            return True
        ahead = False
        for a in self.aircraft.values():
            if a.state == "DEPARTED" and a.slot_id not in self._departed_clear:
                if self._out_of_the_way(rwy, (a.x, a.y), a.heading):
                    self._departed_clear.add(a.slot_id)     # stays clear if it later turns back
                else:
                    ahead = True
        return ahead

    def _track_climb_out(self, frame, ctx, rwy: Runway):
        if ctx.sim.on_ground:
            self._user_climbing = None
        elif self._user_was_on_runway and self._user_climbing is None and \
                rwy.along_cross(self._xy(frame, ctx))[0] < rwy.length:
            self._user_climbing, self._turn_told = time.monotonic(), False
        if self._user_climbing is not None and (
                time.monotonic() - self._user_climbing > DEPARTURE_MAX_SEC
                or self._out_of_the_way(rwy, self._xy(frame, ctx), ctx.sim.heading)):
            self._user_climbing = None

    def _turn_approval(self, ctx, rwy_obj) -> str:
        """Which way a VFR departure may turn, going by the filed destination."""
        destination = (ctx.sim.destination or "").upper()
        runways = get_airport_info(destination).get("runways") if destination not in ("", ctx.airport_icao) else None
        if not runways:
            return "turn on course approved"
        north = runways[0]["lat"] - ctx.sim.lat
        east = (runways[0]["lon"] - ctx.sim.lon) * math.cos(math.radians(ctx.sim.lat))
        off = (math.degrees(math.atan2(east, north)) - rwy_obj["heading"] + 180.0) % 360.0 - 180.0
        if abs(off) < TURNED_DEG:
            return "straight out approved"
        return f"{'right' if off > 0 else 'left'} turn approved"

    def _track_user(self, frame, ctx, rwy: Runway):
        """Drop the user's runway clearances once they have finished with the runway."""
        self._track_climb_out(frame, ctx, rwy)      # before the runway flags are dropped below
        along, cross = rwy.along_cross(self._xy(frame, ctx))
        if self._user_on_runway(frame, ctx, rwy):
            self._user_was_on_runway = True
        elif ctx.sim.on_ground and self._user_was_on_runway and abs(cross) > 75.0:
            self._user_was_on_runway = False
            atc_state.landing_cleared = atc_state.takeoff_cleared = atc_state.runway_entry = False
        elif not ctx.sim.on_ground and self._user_was_on_runway and along > rwy.length * 0.6:
            self._user_was_on_runway = False                    # departed or touch-and-go
            atc_state.has_departed = True
            atc_state.takeoff_cleared = atc_state.landing_cleared = atc_state.runway_entry = False
            runway_state.user_wants_landing = atc_state.clearance_type == "VFR_CIRCUITS"
            self.tower.departed(False)
        if ctx.sim.on_ground:
            runway_state.user_priority = runway_state.user_wants_landing = False
            self._sequence, self._told_go_around = None, False
            runway_state.sequence_note = ""

    # ---------------- the Tower: one plan for everybody ----------------
    def _occupants(self, ctx, frame, rwy: Runway) -> dict:
        left = {"LINEUP": 90.0, "TAKEOFF": 20.0, "LANDING_ROLL": 40.0}
        out = {a.slot_id: (callsign_to_phonetic(a.callsign), left[a.state])
               for a in self.aircraft.values() if a.state in left}
        for a in self.aircraft.values():                       # how long this landing really needs
            if a.state == "LANDING_ROLL":
                togo = a.turnoff - rwy.along_cross((a.x, a.y))[0]
                out[a.slot_id] = (out[a.slot_id][0], max(0.0, togo) / min(max(a.v, 15.0), 28.0) + 30.0)   # it slows down, then has to turn off
        entering = ctx.sim.on_ground and (atc_state.takeoff_cleared or atc_state.runway_entry)
        if entering or self._user_on_runway(frame, ctx, rwy):
            out[USER] = (ctx.phonetic_callsign, 70.0)
        return out

    def _run_tower(self, ctx, frame, rwy: Runway):
        along, cross = rwy.along_cross(self._xy(frame, ctx))
        waiting = ctx.sim.on_ground and abs(cross) <= 250.0 and -300.0 <= along <= rwy.length + 300.0
        lined_up = waiting and atc_state.runway_entry and not atc_state.takeoff_cleared
        if not waiting or atc_state.takeoff_cleared:   # a lined-up user can still be queued
            runway_state.user_ready_at = None

        arrivals = [Arrival(a.slot_id, callsign_to_phonetic(a.callsign), a.aim_dist / max(a.v, 30.0))
                    for a in self.aircraft.values() if a.state == "ON_FINAL"]
        eta = self._user_eta(ctx, frame, rwy)
        self._eta = eta
        if eta is not None:
            arrivals.append(Arrival(USER, ctx.phonetic_callsign, eta, priority=runway_state.user_priority))

        departures = []
        for sid, a in self.aircraft.items():
            in_front = self._ahead_on_ground(a, a.frame, rwy)
            if sid in self._departure_queue or (in_front and a.state in ("TAXI_OUT", "HOLD_SHORT")):
                run = LINEUP_TO_AIRBORNE + (max(0.0, rwy.along_cross((a.x, a.y))[0]) / 14.0 + 30.0 if a.backtrack else 0.0)
                departures.append(Departure(sid, callsign_to_phonetic(a.callsign), a.queued_at or time.monotonic(),
                                            run, in_front, a.perf.name == CLASSES["heavy"].name))
        occupants = self._occupants(ctx, frame, rwy)

        block = ""
        joined = runway_state.user_ready_at
        if waiting and not atc_state.takeoff_cleared and not lined_up:
            backtrack = rwy.length - along < 800.0
            me = Departure(USER, ctx.phonetic_callsign, joined or time.monotonic(),
                           75.0 + (max(0.0, along) / 8.0 if backtrack else 0.0))
            self.tower.update(time.monotonic(), arrivals, departures + [me], occupants)
            block = self.tower.departure_hold(USER)
            if joined is not None:
                departures.append(me)
        self.tower.update(time.monotonic(), arrivals, departures, occupants)
        if lined_up and not self.tower.still_safe(USER):
            block = "traffic"
        if not block and waiting and not atc_state.takeoff_cleared and self._departure_ahead(rwy):
            block = "departing traffic"

        runway_state.departure_block = block
        runway_state.traffic_reason = block if ctx.sim.on_ground else self.tower.landing_hold(USER)
        ident = str(runway_state.active(ctx)["id"])
        runway_state.user_needs_backtrack = waiting and rwy.length - along < 800.0
        runway_state.user_hold_name = reciprocal(ident) if waiting and along > rwy.length / 2 else ident

    def _tell_user(self, ctx, text):
        if not ctx.is_towered:
            return                                      # nobody there to talk to the user
        atc_state.radio_history.append({"role": "assistant", "content": text})
        atc_state.last_call, atc_state.repeats = text, 0      # so "say again" repeats this
        recall.log("ATC", text)
        self._start(self.bus.broadcast(
            self._get_freq(ctx, "TWR"), "Tower", "ATC", text, atc_voice("TWR"),
            to_user=True, distance_nm=ctx.dist_to_airport_nm,
        ))

    def _call_user(self, ctx, rwy_obj):
        """Everything the Tower says to the user without being asked."""
        if not ctx.is_towered:
            return                                      # no clearances, so none are recorded either
        if abs(ctx.sim.com1 - self._get_freq(ctx, "TWR")) > cfg.flightgear.freq_tolerance:
            return
        cs, ident = ctx.phonetic_callsign, str(rwy_obj["id"])
        rwy_said, wind = _spoken_runway(ident), wind_phrase(ctx.sim.wind_dir, ctx.sim.wind_kts)

        if ctx.sim.on_ground:                                   # their departure slot has come
            if runway_state.user_ready_at is None or runway_state.departure_block:
                return
            runway_state.user_ready_at = None
            wants = "backtrack" if runway_state.user_needs_backtrack else runway_state.user_wants
            if wants != "takeoff":
                atc_state.runway_entry = True
                action = "backtrack and line up" if wants == "backtrack" else "line up and wait"
                text = f"{cs}, {action} Runway {rwy_said}, report ready for departure."
            else:
                atc_state.takeoff_cleared = True
                side = atc_state.assigned.get("pattern_dir", "left")
                pattern = (f", make {side} closed traffic, report {side} downwind"
                           if atc_state.clearance_type == "VFR_CIRCUITS" else "")
                text = f"{cs}, {wind}, Runway {rwy_said}, cleared for takeoff{pattern}."
            atc_state.expect_readback = text
            self._tell_user(ctx, text)
            return

        if (self._user_climbing is not None and not self._turn_told
                and atc_state.clearance_type not in ("VFR_CIRCUITS", "IFR_CLEARANCE")
                and ctx.sim.alt_msl - (ctx.sim.ground_elev or 0.0) > 400.0):
            self._turn_told = True
            text = f"{cs}, {self._turn_approval(ctx, rwy_obj)}."
            atc_state.expect_readback = text
            self._tell_user(ctx, text)
            return

        eta = self._eta
        if eta is None or not atc_state.identified:
            return
        me = next((i for i, a in enumerate(self.tower.arrivals) if a.key == USER), 0)
        ahead = self.tower.arrivals[:me]
        hold = self.tower.landing_hold(USER)

        if eta > 60.0:
            self._told_go_around = False                        # a new approach
        if atc_state.landing_cleared:
            if eta < 20.0 and self.tower.occupants and not self._told_go_around:
                self._told_go_around, atc_state.landing_cleared = True, False
                self._tell_user(ctx, f"{cs}, go around, traffic on the runway.")
        elif runway_state.user_wants_landing and not hold and eta <= CLEAR_TO_LAND_AT and self._sequence in (None, "done"):
            atc_state.landing_cleared = True
            text = f"{cs}, {wind}, Runway {rwy_said}, cleared to land."
            atc_state.expect_readback = text
            self._tell_user(ctx, text)
            return

        leg = detect_circuit_leg(ctx, rwy_obj, atc_state.assigned.get("pattern_dir", "left"))
        if self._sequence is None and ahead and leg == "DOWNWIND" and not atc_state.landing_cleared:
            lead = self.aircraft.get(ahead[-1].key)
            if lead is None:
                return
            traffic = f"{TYPE_SPOKEN[lead.perf.name]} on {max(1, round(lead.aim_dist / NM))} mile final"
            number = ORDINALS.get(len(ahead) + 1, "two")
            self._sequence = lead.slot_id
            self._tell_user(ctx, f"{cs}, number {number}, traffic is a {traffic}, report traffic in sight. "
                                 "Extend downwind, I'll call your base.")
            runway_state.sequence_note = f"number {number}, extending downwind"
        elif self._sequence not in (None, "done") and not ahead \
                and all(left < BASE_TO_RUNWAY for _, left in self.tower.occupants.values()):
            self._sequence, runway_state.sequence_note = "done", ""     # said once per approach
            self._tell_user(ctx, f"{cs}, turn base now, number one, Runway {rwy_said}.")

    async def _say(self, freq, ac, lines):
        """Transmit (is_atc, text) lines as one uninterrupted exchange."""
        if not lines:
            return
        assert self._ctx is not None
        controller = "Ground" if "Ground" in lines[0][1] else "Tower"
        role = "GND" if controller == "Ground" else "TWR"

        pilot_dist_nm = _haversine_m(self._ctx.sim.lat,self._ctx.sim.lon, ac.lat, ac.lon) / 1852.0
        atc_dist_nm = self._ctx.dist_to_airport_nm

        await self.bus.exchange(freq, [
            (controller, "ATC", text, atc_voice(role), atc_dist_nm) if is_atc
            else (ac.callsign, "AI_PILOT", text, ac.voice_id, pilot_dist_nm)
            for is_atc, text in lines], about=ac.callsign)

    # ---------------- departures ----------------
    def _spawn_departure(self, ctx: AircraftContext):
        field = self._airfield(ctx)
        if not field:
            return
        graph, frame, airfield, rwy, rwy_obj = field
        pick = self._pick_aircraft(ctx)
        if not pick:
            return
        callsign, model, perf = pick
        stands = list(graph.get("parking", []))
        random.shuffle(stands)
        stand, plans = None, []
        for s in stands:                               # skip stands with no taxi route
            if self._stand_free(s, frame, ctx, perf):
                plans = airfield.plan_departures(s, rwy, perf, self._parked_points(frame, ctx))
                if plans:
                    stand = s
                    break
        if not plans:
            print("[Traffic]: no departure possible (no free stand with a route).")
            return
        assert stand is not None
        x, y = frame.xy(stand["lat"], stand["lon"])
        ac = self._new_aircraft(
            ctx, frame, callsign, model, perf, x=x, y=y,
            heading=float(stand.get("heading") if stand.get("heading") is not None else rwy.hdg),
            spot_name=stand.get("name") or stand.get("apron") or "the apron",
            assigned_runway=str(rwy_obj["id"]))
        print(f"[Traffic]: {callsign} ({perf.name}) at {ac.spot_name}, {len(plans)} route(s), "
              f"taxi {plans[0][1].length:.0f} m, backtrack={plans[0][3]}")
        self._reserved[ac.slot_id] = stand["name"]
        self._reserved_at[ac.slot_id] = (stand["lat"], stand["lon"])
        self._start(self._run_departure(ac, ctx, airfield, rwy, plans), ac.slot_id)

    async def _run_departure(self, ac, ctx, airfield, rwy, plans):
        await asyncio.sleep(random.uniform(4.0, 12.0))
        if ac.slot_id not in self.aircraft:
            return
        gnd, twr = self._get_freq(ctx, "GND"), self._get_freq(ctx, "TWR")
        letter = atis_broadcaster.get_current_letter() or "Alpha"
        ask = AIPhraseology.request_push if plans[0][0] else AIPhraseology.request_taxi
        await self._say(gnd, ac, ask(ac.callsign, ac.spot_name, letter, **self._field(ctx)))

        told, waited = False, 0
        plan = None
        while ac.slot_id in self.aircraft:
            # take the best route that is clear right now; another taxiway beats waiting
            plan = next((p for p in plans
                         if not self.ground.opposes(p[1], p[2], ac.slot_id, self.aircraft)
                         and not self.ground.sits_on(p[1], ac.perf.size, self._others(ac))
                         and self.ground.clear_to_start(ac, p[0], p[1], self.aircraft)), None)
            if plan:
                self._waiting.discard(ac.slot_id)
                break
            self._waiting.add(ac.slot_id)
            if not told and ctx.is_towered:
                told = True
                await self._say(gnd, ac, [(True, f"{callsign_to_phonetic(ac.callsign)}, Ground, "
                                                 "hold position, traffic on the taxiway.")])
            waited += 2
            if waited % 60 == 0:
                print(f"[Traffic]: {ac.callsign} still waiting to leave {ac.spot_name}: {self._why_held(ac, plans[0])}")
            await asyncio.sleep(2.0)
        if ac.slot_id not in self.aircraft:
            return
        assert plan is not None
        push, taxi, hold_s, backtrack = plan
        ac.backtrack = backtrack
        self.ground.register(ac, taxi)                  # from now on the route is ours

        if push:
            ac.state = "PUSHBACK"
            await self._say(gnd, ac, AIPhraseology.push_approved(ac.callsign, **self._field(ctx)))
            if ac.slot_id not in self.aircraft:
                return
            ac.follow(push, 4.0, reverse=True)
            ac.granted = push.length                    # whole push area claimed at once
            if not await self._wait(ac, lambda: ac.arrived):
                return
            await asyncio.sleep(random.uniform(15.0, 30.0))       # disconnect tug
            if ac.slot_id not in self.aircraft:
                return
            await self._say(gnd, ac, AIPhraseology.request_taxi(ac.callsign, ac.spot_name, letter, **self._field(ctx)))

        await self._say(gnd, ac, AIPhraseology.taxi_clearance(
            ac.callsign, ac.assigned_runway, airfield.taxiway_names(taxi, hold_s), **self._field(ctx)))
        if ac.slot_id not in self.aircraft:
            return
        ac.state = "TAXI_OUT"
        ac.follow(taxi, min(cfg.traffic.taxi_speed_kts, ac.perf.taxi_kt), hold_s=hold_s)
        if not await self._wait(ac, lambda: ac.arrived):
            return
        ac.state = "HOLD_SHORT"
        self._departure_queue.append(ac.slot_id)
        ac.queued_at = time.monotonic()
        await asyncio.sleep(random.uniform(8.0, 15.0))
        if ac.slot_id not in self.aircraft:
            return
        await self._say(twr, ac, AIPhraseology.ready_for_departure(ac.callsign, ac.assigned_runway, **self._field(ctx)))

        def hold():
            return self.tower.departure_hold(ac.slot_id)

        if hold():
            await self._say(twr, ac, AIPhraseology.hold_short(ac.callsign, ac.assigned_runway, hold(), **self._field(ctx)))
        if not await self._wait(ac, lambda: not hold()):
            return
        self._departure_queue.remove(ac.slot_id)
        # claim the runway at once, so nobody else is granted it before the next tick
        self.tower.occupants[ac.slot_id] = (callsign_to_phonetic(ac.callsign), LINEUP_TO_AIRBORNE)
        ac.state = "LINEUP"
        await self._say(twr, ac, AIPhraseology.line_up(ac.callsign, ac.assigned_runway, backtrack, **self._field(ctx)))
        if ac.slot_id not in self.aircraft:
            return
        ac.hold_s = None
        if backtrack:
            ac.vmax = 30 * 0.514444        # don't block the runway longer than needed
        if not await self._wait(ac, lambda: ac.arrived):
            return
        if not await self._wait(ac, lambda: self.tower.still_safe(ac.slot_id) and not self._departure_ahead(rwy)):
            return
        await self._say(twr, ac, AIPhraseology.takeoff(
            ac.callsign, ac.assigned_runway, wind_phrase(ctx.sim.wind_dir, ctx.sim.wind_kts), **self._field(ctx)))
        await asyncio.sleep(random.uniform(3.0, 7.0))
        if ac.slot_id not in self.aircraft:
            return
        if not await self._wait(ac, lambda: self.tower.still_safe(ac.slot_id, 15.0)):
            return
        ac.state = "TAKEOFF"
        ac.start_takeoff()
        if not await self._wait(ac, lambda: ac.agl_ft > 200.0):
            return
        ac.state = "DEPARTED"
        self.tower.departed(ac.perf.name == CLASSES["heavy"].name)
        self.ground.remove(ac.slot_id)
        self._reserved.pop(ac.slot_id, None)
        if await self._wait(ac, lambda: ac.travelled > cfg.traffic.despawn_dist_nm * 1852.0):
            self.despawn(ac.slot_id)

    def _others(self, ac):
        return {sid: a for sid, a in self.aircraft.items() if a is not ac and a.state != "PARKED"}

    def _why_held(self, ac, plan) -> str:
        push, taxi, hold_s, _ = plan
        if self.ground.opposes(taxi, hold_s, ac.slot_id, self.aircraft):
            return "another route uses its taxiway the opposite way"
        if self.ground.sits_on(taxi, ac.perf.size, self._others(ac)):
            return "an aircraft or you are standing on its route"
        return "the push back area is not clear"

    # ---------------- arrivals ----------------
    def _spawn_arrival(self, ctx: AircraftContext):
        if any(a.state in ("PARKED", "PUSHBACK") and a.slot_id in self._reserved and a.turnoff == 0.0
               for a in self.aircraft.values()):
            return              # arrivals claim taxiways; let a departure at its stand get away first
        field = self._airfield(ctx)
        pick = self._pick_aircraft(ctx)
        if not field or not pick:
            return
        graph, frame, airfield, rwy, rwy_obj = field
        callsign, model, perf = pick
        miles = perf.final_nm or cfg.traffic.final_approach_nm
        if not self.tower.room_for_arrival(miles * NM / (perf.v_app * 0.514444)):
            return                                      # no slot: try again later
        stands = list(graph.get("parking", []))
        random.shuffle(stands)
        choice = None
        stand = None
        for stand in stands:
            if not self._stand_free(stand, frame, ctx, perf):
                continue
            # first exit that is neither occupied nor about to be used the other way
            choice = next((p for p in airfield.plan_arrivals(rwy, stand, perf, self._parked_points(frame, ctx))
                           if not self.ground.opposes(p[0], p[0].length, None, self.aircraft)
                           and not self.ground.sits_on(p[0], perf.size, self.aircraft)), None)
            if choice:
                break
        if not choice:
            return                                      # no clear way in: try again later
        assert stand is not None
        path, turnoff = choice
        ac = self._new_aircraft(ctx, frame, callsign, model, perf, state="ON_FINAL",
                                assigned_runway=str(rwy_obj["id"]), spot_name=stand.get("name") or "the apron")
        self._reserved[ac.slot_id] = stand["name"]
        self._reserved_at[ac.slot_id] = (stand["lat"], stand["lon"])
        self.ground.register(ac, path)
        ac.turnoff, ac.exit_xy = turnoff, rwy.at(turnoff)
        ac.start_approach(rwy.at(rwy.displaced + perf.aim_m), rwy.hdg,
                          (perf.final_nm or cfg.traffic.final_approach_nm) * 1852.0)
        self._start(self._run_arrival(ac, ctx, airfield, rwy, path, turnoff), ac.slot_id)

    async def _run_arrival(self, ac, ctx, airfield, rwy, path, turnoff):
        twr, gnd = self._get_freq(ctx, "TWR"), self._get_freq(ctx, "GND")
        await self._say(twr, ac, AIPhraseology.report_final(
            ac.callsign, ac.assigned_runway, ac.perf.final_nm or cfg.traffic.final_approach_nm, **self._field(ctx)))

        reason, cleared = None, False
        while ac.slot_id in self.aircraft and ac.mode != "ROLLOUT":
            seconds = ac.aim_dist / max(ac.v, 30.0)
            hold = self.tower.landing_hold(ac.slot_id)
            if not cleared and seconds <= 60.0 and not hold:
                cleared = True                          # not awaited: it keeps flying meanwhile
                self._start(self._say(twr, ac, AIPhraseology.landing(
                    ac.callsign, ac.assigned_runway, wind_phrase(ctx.sim.wind_dir, ctx.sim.wind_kts), **self._field(ctx))))
            if ac.agl_ft > 30.0 and (self.tower.must_go_around(ac.slot_id) or (not cleared and seconds < 12.0)):
                reason = hold or "runway occupied"
                break
            await asyncio.sleep(0.2)
        if ac.slot_id not in self.aircraft:
            return
        if reason:
            ac.state = "DEPARTED"
            self.ground.remove(ac.slot_id)
            self._reserved.pop(ac.slot_id, None)
            ac.go_around()
            self._start(self._say(twr, ac, AIPhraseology.go_around(ac.callsign, reason, ac.assigned_runway, **self._field(ctx))))
            if await self._wait(ac, lambda: ac.travelled > cfg.traffic.despawn_dist_nm * 1852.0):
                self.despawn(ac.slot_id)
            return
        ac.state = "LANDING_ROLL"
        if not await self._wait(ac, lambda: rwy.along_cross((ac.x, ac.y))[0] >= turnoff):
            return
        speed = ac.v
        ac.follow(path, min(cfg.traffic.taxi_speed_kts, ac.perf.taxi_kt))
        ac.v, ac.granted = speed, min(path.length, speed * speed / 2.0 + 20.0)

        def vacated():
            return ac.arrived or abs(rwy.along_cross((ac.x, ac.y))[1]) > 75.0
        if not await self._wait(ac, vacated):
            return
        ac.state = "TAXI_IN"
        await self._say(gnd, ac, AIPhraseology.runway_vacated(
            ac.callsign, ac.assigned_runway, ac.spot_name, airfield.taxiway_names(path, path.length), **self._field(ctx)))
        if not await self._wait(ac, lambda: ac.arrived):
            return
        ac.state = "PARKED"
        self.ground.remove(ac.slot_id)
        await asyncio.sleep(60.0)
        self.despawn(ac.slot_id)

    # ---------------- shared ----------------
    def _stand_free(self, stand, frame, ctx, perf) -> bool:
        mine = getattr(atc_state, "user_stand", None)
        if mine and _haversine_m(stand["lat"], stand["lon"], *mine) < 40.0:
            return False                                # Ground has given it to the user
        if stand["name"] in self._reserved.values() or not self._is_spot_clear(stand["lat"], stand["lon"], ctx):
            return False
        p = frame.xy(stand["lat"], stand["lon"])        # not where someone else will drive past
        return not any((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 < (perf.size + 10.0) ** 2
                       for path, end in self.ground.routes.values()
                       for q in (path.point(s) for s in range(0, int(end), 10)))

    def _clear_opposite_end(self, ident: str):
        """CTAF: the runway has been turned round, so remove traffic still set up for the other end.
        Anyone already rolling is left to finish."""
        for slot, ac in list(self.aircraft.items()):
            if ac.assigned_runway == reciprocal(ident) and ac.state in (
                    "PARKED", "PUSHBACK", "TAXI_OUT", "HOLD_SHORT", "LINEUP", "ON_FINAL"):
                if ac.state == "PARKED" and ac.turnoff:     # an arrival that has finished
                    continue
                print(f"[Traffic]: runway {ident} is in use, removing {ac.callsign} from {ac.assigned_runway}.")
                self.despawn(slot)

    def _move_ground_traffic(self, ctx: AircraftContext):
        rwy_obj = runway_state.active(ctx)
        if not ctx.is_towered:
            self._clear_opposite_end(str(rwy_obj["id"]))
        self.ground.user_xy = None
        if "lat" in rwy_obj:
            frame = Frame(rwy_obj["lat"], rwy_obj["lon"])
            rwy = Runway(frame, rwy_obj)
            if ctx.sim.on_ground:
                self.ground.user_xy = self._xy(frame, ctx)
            perf = classify(ctx.sim.aircraft_type)
            self._track_user(frame, ctx, rwy)
            self._run_tower(ctx, frame, rwy)
            self._call_user(ctx, rwy_obj)
        if not self.aircraft:
            return
        self.ground.update(self.aircraft)
        now = time.monotonic()
        for ac in list(self.aircraft.values()):
            held = ac.mode == "TAXI" and ac.block_s is not None and ac.v < 0.1
            if not held:
                if ac.squeeze and ac.blocker is None:
                    ac.squeeze = False
                ac.held_since, ac.held_told = None, False
                continue
            ac.held_since = ac.held_since or now
            waited = now - ac.held_since
            if ctx.is_towered and waited > 8.0 and not ac.held_told and ac.state in ("TAXI_OUT", "TAXI_IN"):
                ac.held_told = True
                self._start(self._say(self._get_freq(ctx, "GND"), ac, [
                    (True, f"{callsign_to_phonetic(ac.callsign)}, Ground, hold position, give way to traffic ahead.")]))
            if waited > 20.0 and not ac.squeeze and self._in_deadlock(ac):
                ac.squeeze = True
                print(f"[Ground]: {ac.callsign} and traffic are nose to nose, creeping past.")
            if waited > 90.0 and self._in_deadlock(ac) or waited > 1200.0:
                print(f"[Ground]: {ac.callsign} deadlocked, removing it.")
                self.despawn(ac.slot_id)

    def _in_deadlock(self, ac) -> bool:
        """A waits for B waits for ... waits for A. A long but moving queue is not a deadlock."""
        seen, cur = set(), ac
        while cur is not None and cur.slot_id not in seen:
            seen.add(cur.slot_id)
            nxt = self.aircraft.get(cur.blocker) if cur.blocker is not None else None
            if nxt is None or nxt.held_since is None:
                return False
            cur = nxt
        return cur is ac

    def despawn(self, slot_id: int):
        ac = self.aircraft.pop(slot_id, None)
        if ac:
            send_fg_atc_text(ai_cmd=f"DEL:{slot_id}")
        if slot_id in self._departure_queue:
            self._departure_queue.remove(slot_id)
        self.ground.remove(slot_id)
        self._reserved.pop(slot_id, None)

    def get_prompt_traffic_summary(self, ctx: AircraftContext) -> str:
        if not self.aircraft:
            return ""
        lines = ["LIVE AIRPORT TRAFFIC (DO NOT INVENT OTHER AIRCRAFT):"]
        for ac in self.aircraft.values():
            dist_nm = _haversine_m(ac.lat, ac.lon, ctx.sim.lat, ctx.sim.lon) / 1852.0
            rwy_flag = " [RUNWAY OCCUPIED]" if ac.state in RUNWAY_OCCUPIED_STATES else ""
            lines.append(
                f"- {callsign_to_phonetic(ac.callsign)} ({ac.aircraft_type}): {ac.state} Runway {ac.assigned_runway}, {dist_nm:.1f} NM from user.{rwy_flag}"
            )
        return "\n".join(lines)

    async def run_loop(self, state: dict[str, AircraftContext | None]):
        period = 1.0 / cfg.traffic.update_hz
        last = time.monotonic()
        while True:
            await asyncio.sleep(period)
            now = time.monotonic()
            dt, last = min(0.5, now - last), now      # real elapsed time, not nominal
            try:
                ctx = state.get("ctx")
                if ctx is not None and ctx.sim.fg_connected:
                    try:
                        self.handoff.update(ctx)          # works even with AI traffic off
                    except Exception:
                        traceback.print_exc()
                if not cfg.traffic.enabled or ctx is None or not ctx.sim.fg_connected:
                    self._state_since.clear()   # paused: don't count a dropout against the watchdog
                    continue
                if self._airport != ctx.airport_icao and (self._airport is None or ctx.dist_to_airport_nm <= 25.0):
                    if self._airport is not None:
                        self.reset()
                    self._airport = ctx.airport_icao
                self._ctx = ctx
                if not ctx.sim.on_ground:
                    atc_state.user_stand = None
                atc_state.taken_stands = [(a.lat, a.lon) for a in self.aircraft.values() if a.on_ground] + \
                    [at for slot, at in self._reserved_at.items() if slot in self._reserved]

                if not self._purged_session:
                    send_fg_atc_text(ai_cmd="PURGE")
                    self._purged_session = True

                if len(self.aircraft) < cfg.traffic.max_aircraft and (now - self._last_spawn_time) >= cfg.traffic.spawn_interval_sec:
                    self._last_spawn_time = now           # don't retry a failed spawn every tick
                    self._spawn_traffic(ctx)

                self._move_ground_traffic(ctx)
                self._remove_stuck()
                packets = []
                for ac in list(self.aircraft.values()):
                    ac.tick(dt)
                    packets.append(
                        f"UPD:{ac.slot_id}:{ac.callsign}:{ac.model_path}:"
                        f"{ac.lat:.7f}:{ac.lon:.7f}:{ac.alt_ft:.1f}:"
                        f"{ac.heading:.2f}:{ac.pitch:.2f}:{ac.roll:.2f}:{ac.speed_kts:.1f}:{int(ac.on_ground)}:"
                        f"{ac.agl_ft:.2f}:{ac.perf.gear_ft:.1f}:{lights_and_flaps(ac)}")
                if packets:
                    packets.insert(0, f"T:{now:.3f}")       # lets Nasal replay motion smoothly
                    send_fg_atc_text(ai_cmd=";".join(packets))
            except Exception:
                traceback.print_exc()          # one bad tick must not end all traffic
