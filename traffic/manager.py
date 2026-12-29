import asyncio
import json
from dataclasses import replace
import random
import time
from airports.database import get_airport_info
from airports.taxi_router import _haversine_m, get_sim_graph
from atc_engine.atis import atis_broadcaster
from atc_engine.brain import state as atc_state
from atc_engine.pattern_tracker import detect_circuit_leg
from atc_engine.prompts import _spoken_runway
from atc_engine.runway import runway_state
from audio.radio_bus import FrequencyBus
from config import BASE_DIR, cfg
from flightgear.client import callsign_to_phonetic, send_fg_atc_text
from flightgear.models import AircraftContext
from traffic.airfield import Airfield, Runway
from traffic.classes import CLASSES, classify
from traffic.ground import GroundController
from traffic.motion import Frame, turn_angle
from traffic.mover import GLIDE, AIAircraft
from traffic.phraseology import AIPhraseology, wind_phrase

HEAVY_WAKE_SEC = 120.0
# models with no airline on them, which local callsigns can use
PLAIN_MODELS = ("default", "fallback", "nowinglets", "main-winglets", "fokker70.xml")
# written by tools/scan_models.py; feet to raise each model so its wheels touch the ground
_OFFSETS = BASE_DIR / "gear_offsets.json"
GEAR_FT = json.loads(_OFFSETS.read_text()) if _OFFSETS.exists() else {}
# part of a model's file name -> the airline painted on it
LIVERIES = {
    "-KLM": "KLM", "-BritishAirways": "BAW", "-AirFrance": "AFR", "-Lufthansa": "DLH",
    "-Brussels": "BEL", "-Swiss": "SWR", "-Finnair": "FIN", "-LOT": "LOT", "-Luxair": "LGL",
    "-RoyalJordanian": "RJA", "-Siberian": "SBI", "-Tarom": "ROT", "-AirTransat": "TSC",
    "-American": "AAL", "-UnitedAirlines": "UAL", "-Delta": "DAL", "-UPS": "UPS",
    "-FedEx": "FDX", "-Condor": "CFG", "-Jet2": "EXS", "-IcelandAir": "ICE", "-AirChina": "CCA",
    "-DHL": "BCS", "-AirAstana": "KZR", "-Azerbaijan": "AHY", "-UzbekistanAirways": "UZB", "-Turkmenistan": "TUA",
}

RUNWAY_OCCUPIED_STATES = ("LINEUP", "TAKEOFF", "LANDING_ROLL")


NM = 1852.0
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
        self.aircraft: dict[int, AIAircraft] = {}
        self._next_slot = 1
        self._last_spawn_time = 0.0
        self._purged_session = False
        self._last_heavy_departure = -HEAVY_WAKE_SEC
        self._user_was_on_runway = False
        self._waiting: set[int] = set()     # departures that can't leave their stand yet
        self._sequence = None               # AI slot the user follows, or "done"
        self._departure_queue: list[int] = []
        self._runway_owner: int | None = None     # one lock for the runway system
        self.ground = GroundController()
        self._reserved: dict[int, str] = {}       # slot -> stand name
        self._arrival_pending = False
        self._tasks: set = set()
        self._ctx = None

    def _get_freq(self, ctx: AircraftContext, role: str) -> float:
        """Return the frequency for a given ATC role (TWR, GND, ATIS) if available, otherwise return COM1."""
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
        used = {ac.callsign for ac in self.aircraft.values()} | {ctx.sim.raw_callsign}
        free = [c for c in cfg.traffic.callsigns if c not in used]
        models = [(m, classify(m)) for m in cfg.traffic.ai_models]
        light = [m for m in models if m[1] == "light"]
        jets = [m for m in models if m[1] not in (None, "light")]
        local_light = [c for c in free if c.startswith("5X-")]
        local_air = [c for c in free if not c.startswith("5X-")]
        airline = lambda path: next((code for key, code in LIVERIES.items() if key in path), None)
        painted = [m for m in jets if airline(m[0])]
        plain = [m for m in jets if not airline(m[0]) and any(k in m[0] for k in PLAIN_MODELS)]

        if light and local_light and (not jets or random.random() < 0.3):
            (path, name), callsign = random.choice(light), random.choice(local_light)
        elif plain and local_air and (not painted or random.random() < 0.5):
            (path, name), callsign = random.choice(plain), random.choice(local_air)
        elif painted:
            path, name = random.choice(painted)
            callsign = f"{airline(path)}{random.randint(100, 999)}"
            if callsign in used:
                return None
        else:
            return None
        return callsign, path, replace(CLASSES[name], gear_ft=GEAR_FT.get(path, 0.0))

    def _spawn_traffic(self, ctx: AircraftContext):
        if random.random() < cfg.traffic.arrival_probability:
            self._spawn_arrival(ctx)
        else:
            self._spawn_departure(ctx)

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
            model_path=model, voice_id=random.choice(cfg.traffic.ai_voices),
            frame=frame, field_ft=float(elev), **kw)
        self._next_slot += 1
        self.aircraft[ac.slot_id] = ac
        self._last_spawn_time = time.monotonic()
        return ac

    def _parked_points(self, frame, ctx):
        """Where things are standing still, so new routes can go round them."""
        return [(a.x, a.y) for a in self.aircraft.values() if a.on_ground and a.v < 0.5
                and a.state != "PARKED"] + [frame.xy(ctx.sim.lat, ctx.sim.lon)]

    def _start(self, coro):
        task = asyncio.create_task(coro)
        self._tasks.add(task)

        def done(t):
            self._tasks.discard(t)
            if not t.cancelled() and t.exception():
                print(f"[Traffic Error]: {t.exception()!r}")   # otherwise failures are silent
        task.add_done_callback(done)

    async def _wait(self, ac, condition):
        while ac.slot_id in self.aircraft and not condition():
            await asyncio.sleep(0.2)
        return ac.slot_id in self.aircraft

    def _user_on_runway(self, frame, ctx, rwy: Runway) -> bool:
        ctx = self._ctx or ctx
        return ctx.sim.on_ground and rwy.contains(frame.xy(ctx.sim.lat, ctx.sim.lon), 60.0)

    def _user_has_runway(self, frame, ctx, rwy: Runway) -> bool:
        """Cleared to use it, sitting on it, or visibly on short final."""
        ctx = self._ctx or ctx
        if atc_state.landing_cleared or (ctx.sim.on_ground and getattr(atc_state, "runway_entry", False)):
            return True
        if atc_state.takeoff_cleared and ctx.sim.on_ground and not atc_state.has_departed:
            return True
        if self._user_on_runway(frame, ctx, rwy):
            return True
        along, cross = rwy.along_cross(frame.xy(ctx.sim.lat, ctx.sim.lon))
        height_ft = ctx.sim.alt_msl - (ctx.sim.ground_elev or 0.0)
        return (not ctx.sim.on_ground and -3 * 1852.0 < along < rwy.length and abs(cross) < 200.0
                and height_ft < 1200.0 and abs(turn_angle(ctx.sim.heading, rwy.hdg)) < 30.0)

    def _track_user(self, frame, ctx, rwy: Runway):
        """Drop the user's runway clearances once they have finished with the runway."""
        along, cross = rwy.along_cross(frame.xy(ctx.sim.lat, ctx.sim.lon))
        if self._user_on_runway(frame, ctx, rwy):
            self._user_was_on_runway = True
        elif ctx.sim.on_ground and self._user_was_on_runway and abs(cross) > 75.0:
            self._user_was_on_runway = False
            atc_state.landing_cleared = atc_state.takeoff_cleared = atc_state.runway_entry = False
        elif not ctx.sim.on_ground and along > rwy.length and ctx.sim.groundspeed > 50.0:
            self._user_was_on_runway = False                    # departed or touch-and-go
            atc_state.has_departed = True
            atc_state.landing_cleared = atc_state.runway_entry = False

    def _tell_user(self, ctx, text):
        atc_state.radio_history.append({"role": "assistant", "content": text})
        self._start(self.bus.broadcast(self._get_freq(ctx, "TWR"), "Tower", "ATC", text, cfg.audio.voice, to_user=True))

    def _sequence_user(self, ctx, rwy_obj):
        """Give the user a place behind AI arrivals, then call their base turn."""
        if ctx.sim.on_ground:
            self._sequence = None
            runway_state.sequence_note = ""
            return
        tuned = abs(ctx.sim.com1 - self._get_freq(ctx, "TWR")) <= cfg.flightgear.freq_tolerance
        if not tuned or not atc_state.identified:
            return
        finals = sorted((a for a in self.aircraft.values() if a.state == "ON_FINAL"), key=lambda a: a.aim_dist)
        cs, rwy_said = ctx.phonetic_callsign, _spoken_runway(rwy_obj["id"])

        if self._sequence is None:
            leg = detect_circuit_leg(ctx, rwy_obj, atc_state.assigned.get("pattern_dir", "left"))
            if leg != "DOWNWIND" or not finals or atc_state.landing_cleared:
                return
            lead = finals[-1]
            number = ORDINALS.get(len(finals) + 1, "two")
            traffic = f"{TYPE_SPOKEN[lead.perf.name]} on {max(1, round(lead.aim_dist / NM))} mile final"
            self._sequence = lead.slot_id
            self._tell_user(ctx, f"{cs}, number {number}, traffic is a {traffic}, report traffic in sight. "
                                 "Extend downwind, I'll call your base.")
            runway_state.sequence_note = (
                f"Sequencing: the user is number {number} behind a {traffic}, extending downwind, and Tower "
                "will call their base turn. If they report the traffic in sight, reply only that they are "
                f"number {number}, follow that traffic, and you will call their base.")
        elif self._sequence != "done":
            lead = self.aircraft.get(self._sequence)
            if lead and lead.state == "ON_FINAL" and lead.aim_dist > 1.5 * NM:
                return
            self._sequence, runway_state.sequence_note = "done", ""
            place = "number two" if lead and lead.state in ("ON_FINAL", "LANDING_ROLL") else "number one"
            self._tell_user(ctx, f"{cs}, turn base now, {place}, Runway {rwy_said}.")

    def _runway_reason(self) -> str:
        """Why AI traffic stops the user using the runway, or an empty string."""
        owner = self.aircraft.get(self._runway_owner)
        if owner:
            doing = "landing traffic" if owner.state in ("ON_FINAL", "LANDING_ROLL") else "departing traffic"
            return f"{doing}, {callsign_to_phonetic(owner.callsign)}"
        for ac in self.aircraft.values():
            if ac.state == "ON_FINAL" and ac.aim_dist < 4 * 1852.0:
                return (f"traffic on {max(1, round(ac.aim_dist / 1852.0))} mile final, "
                        f"{callsign_to_phonetic(ac.callsign)}")
        return ""

    def _try_lock_runway(self, ac, ctx, rwy: Runway) -> bool:
        if self._runway_owner != ac.slot_id and self._user_has_runway(ac.frame, ctx, rwy):
            return False
        if self._runway_owner is None or self._runway_owner not in self.aircraft:
            self._runway_owner = ac.slot_id
        return self._runway_owner == ac.slot_id

    def _release_runway(self, ac):
        if self._runway_owner == ac.slot_id:
            self._runway_owner = None

    async def _say(self, freq, ac, lines):
        """Transmit (is_atc, text) lines as one uninterrupted exchange."""
        controller = "Ground" if "Ground" in lines[0][1] else "Tower"
        await self.bus.exchange(freq, [
            (controller, "ATC", text, cfg.audio.voice) if is_atc else (ac.callsign, "AI_PILOT", text, ac.voice_id)
            for is_atc, text in lines])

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
        x, y = frame.xy(stand["lat"], stand["lon"])
        ac = self._new_aircraft(
            ctx, frame, callsign, model, perf, x=x, y=y,
            heading=float(stand.get("heading") if stand.get("heading") is not None else rwy.hdg),
            spot_name=stand.get("name") or stand.get("apron") or "the apron",
            assigned_runway=str(rwy_obj["id"]))
        print(f"[Traffic]: {callsign} ({perf.name}) at {ac.spot_name}, {len(plans)} route(s), "
              f"taxi {plans[0][1].length:.0f} m, backtrack={plans[0][3]}")
        self._reserved[ac.slot_id] = stand["name"]
        self._start(self._run_departure(ac, ctx, airfield, rwy, plans))

    async def _run_departure(self, ac, ctx, airfield, rwy, plans):
        await asyncio.sleep(random.uniform(4.0, 12.0))
        if ac.slot_id not in self.aircraft:
            return
        gnd, twr = self._get_freq(ctx, "GND"), self._get_freq(ctx, "TWR")
        letter = atis_broadcaster.get_current_letter() or "Alpha"
        ask = AIPhraseology.request_push if plans[0][0] else AIPhraseology.request_taxi
        await self._say(gnd, ac, [ask(ac.callsign, ac.spot_name, letter)])

        told, waited = False, 0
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
            if not told:
                told = True
                await self._say(gnd, ac, [(True, f"{callsign_to_phonetic(ac.callsign)}, Ground, "
                                                 "hold position, traffic on the taxiway.")])
            waited += 2
            if waited % 60 == 0:
                print(f"[Traffic]: {ac.callsign} still waiting to leave {ac.spot_name}: {self._why_held(ac, plans[0])}")
            await asyncio.sleep(2.0)
        if ac.slot_id not in self.aircraft:
            return
        push, taxi, hold_s, backtrack = plan
        ac.backtrack = backtrack
        self.ground.register(ac, taxi)                  # from now on the route is ours

        if push:
            ac.state = "PUSHBACK"
            await self._say(gnd, ac, AIPhraseology.push_approved(ac.callsign))
            if ac.slot_id not in self.aircraft:
                return
            ac.follow(push, 4.0, reverse=True)
            ac.granted = push.length                    # whole push area claimed at once
            if not await self._wait(ac, lambda: ac.arrived):
                return
            await asyncio.sleep(random.uniform(15.0, 30.0))       # disconnect tug
            if ac.slot_id not in self.aircraft:
                return
            await self._say(gnd, ac, [AIPhraseology.request_taxi(ac.callsign, ac.spot_name, letter)])

        await self._say(gnd, ac, AIPhraseology.taxi_clearance(
            ac.callsign, ac.assigned_runway, airfield.taxiway_names(taxi, hold_s)))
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
        await self._say(twr, ac, [AIPhraseology.ready_for_departure(ac.callsign, ac.assigned_runway)])

        def my_turn():
            wake_clear = ac.perf.name == CLASSES["heavy"].name \
                or time.monotonic() - self._last_heavy_departure >= HEAVY_WAKE_SEC
            return (wake_clear and self._next_departure() == ac.slot_id and not self._arrival_close(rwy)
                    and not self._arrival_pending and self._try_lock_runway(ac, ctx, rwy))
        if not my_turn():
            await self._say(twr, ac, AIPhraseology.hold_short(
                ac.callsign, ac.assigned_runway, self._runway_reason() or "traffic"))
            if not await self._wait(ac, my_turn):
                return
        self._departure_queue.remove(ac.slot_id)
        ac.state = "LINEUP"
        await self._say(twr, ac, AIPhraseology.line_up(ac.callsign, ac.assigned_runway, backtrack))
        if ac.slot_id not in self.aircraft:
            return
        ac.hold_s = None
        if backtrack:
            ac.vmax = 30 * 0.514444        # don't block the runway longer than needed
        if not await self._wait(ac, lambda: ac.arrived):
            return
        # look again: the player may have been let onto the runway or be on short final
        if not await self._wait(ac, lambda: not self._user_has_runway(ac.frame, ctx, rwy)):
            return
        await self._say(twr, ac, AIPhraseology.takeoff(
            ac.callsign, ac.assigned_runway, wind_phrase(ctx.sim.wind_dir, ctx.sim.wind_kts)))
        await asyncio.sleep(random.uniform(3.0, 7.0))
        if ac.slot_id not in self.aircraft:
            return
        ac.state = "TAKEOFF"
        ac.start_takeoff()
        if not await self._wait(ac, lambda: ac.agl_ft > 200.0):
            return
        if ac.perf.name == CLASSES["heavy"].name:
            self._last_heavy_departure = time.monotonic()
        ac.state = "DEPARTED"
        self._release_runway(ac)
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

    def _next_departure(self):
        """Tower's order: whoever can go from where they are comes before anyone who must backtrack."""
        self._departure_queue = [s for s in self._departure_queue if s in self.aircraft]
        now = time.monotonic()
        coming = any(a.state == "TAXI_OUT" and a.v > 0.5 and not a.backtrack and a.hold_s is not None
                     and a.hold_s - a.s < 500.0 for a in self.aircraft.values())

        def rank(sid):
            a = self.aircraft[sid]
            return (a.backtrack and now - a.queued_at < 420.0, a.queued_at)
        ready = [s for s in self._departure_queue
                 if not (rank(s)[0] and coming)]        # backtracker lets a nearby full-length one go first
        return min(ready, key=rank) if ready else None

    # ---------------- arrivals ----------------
    def _arrival_close(self, rwy: Runway) -> bool:
        return any(a.state == "ON_FINAL" for a in self.aircraft.values())

    def _spawn_arrival(self, ctx: AircraftContext):
        if self._waiting & set(self.aircraft):
            return              # arrivals claim taxiways; let the departures that are stuck go first
        if self._arrival_close(None):
            return
        self._arrival_pending = self._runway_owner in self.aircraft
        if self._arrival_pending:
            return              # next in line: departures wait, we appear once the runway is free
        field = self._airfield(ctx)
        pick = self._pick_aircraft(ctx)
        if not field or not pick:
            return
        graph, frame, airfield, rwy, rwy_obj = field
        callsign, model, perf = pick
        stands = list(graph.get("parking", []))
        random.shuffle(stands)
        choice = None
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
        path, turnoff = choice
        ac = self._new_aircraft(ctx, frame, callsign, model, perf, state="ON_FINAL",
                                assigned_runway=str(rwy_obj["id"]), spot_name=stand.get("name") or "the apron")
        self._reserved[ac.slot_id] = stand["name"]
        self.ground.register(ac, path)
        ac.start_approach(rwy.at(rwy.displaced + perf.aim_m), rwy.hdg,
                          (perf.final_nm or cfg.traffic.final_approach_nm) * 1852.0)
        self._start(self._run_arrival(ac, ctx, rwy, path, turnoff))

    async def _run_arrival(self, ac, ctx, rwy, path, turnoff):
        twr, gnd = self._get_freq(ctx, "TWR"), self._get_freq(ctx, "GND")
        await self._say(twr, ac, AIPhraseology.report_final(
            ac.callsign, ac.assigned_runway, ac.perf.final_nm or cfg.traffic.final_approach_nm))

        if not await self._wait(ac, lambda: ac.aim_dist < (1.0 if ac.perf.name == "C172" else 2.0) * 1852.0):
            return
        reason = None
        if not self._try_lock_runway(ac, ctx, rwy):
            reason = "runway occupied"
        else:
            # not awaited: the aircraft keeps flying while this is being said
            self._start(self._say(twr, ac, AIPhraseology.landing(
                ac.callsign, ac.assigned_runway, wind_phrase(ctx.sim.wind_dir, ctx.sim.wind_kts))))

            def incursion():
                return ac.agl_ft > 30.0 and self._user_on_runway(ac.frame, ctx, rwy)
            if not await self._wait(ac, lambda: ac.mode == "ROLLOUT" or incursion()):
                return
            if ac.mode != "ROLLOUT":
                reason = "traffic on the runway"

        if reason:
            ac.state = "DEPARTED"
            self._release_runway(ac)
            self.ground.remove(ac.slot_id)
            self._reserved.pop(ac.slot_id, None)
            ac.go_around()
            self._start(self._say(twr, ac, AIPhraseology.go_around(ac.callsign, reason)))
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
        self._release_runway(ac)
        ac.state = "TAXI_IN"
        await self._say(gnd, ac, AIPhraseology.runway_vacated(ac.callsign, ac.assigned_runway, ac.spot_name))
        if not await self._wait(ac, lambda: ac.arrived):
            return
        ac.state = "PARKED"
        self.ground.remove(ac.slot_id)
        await asyncio.sleep(60.0)
        self.despawn(ac.slot_id)

    # ---------------- shared ----------------
    def _stand_free(self, stand, frame, ctx, perf) -> bool:
        if stand["name"] in self._reserved.values() or not self._is_spot_clear(stand["lat"], stand["lon"], ctx):
            return False
        p = frame.xy(stand["lat"], stand["lon"])        # not where someone else will drive past
        return not any((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 < (perf.size + 10.0) ** 2
                       for path, end in self.ground.routes.values()
                       for q in (path.point(s) for s in range(0, int(end), 10)))

    def _move_ground_traffic(self, ctx: AircraftContext):
        if self._arrival_pending and self._runway_owner not in self.aircraft \
                and len(self.aircraft) < cfg.traffic.max_aircraft:
            self._arrival_pending = False
            self._spawn_arrival(ctx)
        runway_state.traffic_reason = self._runway_reason()
        rwy_obj = runway_state.active(ctx)
        if "lat" in rwy_obj:
            user_frame = Frame(rwy_obj["lat"], rwy_obj["lon"])
            self._track_user(user_frame, ctx, Runway(user_frame, rwy_obj))
            self._sequence_user(ctx, rwy_obj)
        if not self.aircraft:
            return
        frame = next(iter(self.aircraft.values())).frame
        self.ground.user_xy = frame.xy(ctx.sim.lat, ctx.sim.lon)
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
            if waited > 8.0 and not ac.held_told and ac.state in ("TAXI_OUT", "TAXI_IN"):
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
            nxt = self.aircraft.get(cur.blocker)
            if nxt is None or nxt.held_since is None:
                return False
            cur = nxt
        return cur is ac

    def despawn(self, slot_id: int):
        ac = self.aircraft.pop(slot_id, None)
        if ac:
            self._release_runway(ac)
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
            ctx = state.get("ctx")
            if not cfg.traffic.enabled or ctx is None or not ctx.sim.fg_connected:
                continue
            self._ctx = ctx

            if not self._purged_session:
                send_fg_atc_text(ai_cmd="PURGE")
                self._purged_session = True

            if len(self.aircraft) < cfg.traffic.max_aircraft and (now - self._last_spawn_time) >= cfg.traffic.spawn_interval_sec:
                self._last_spawn_time = now           # don't retry a failed spawn every tick
                self._spawn_traffic(ctx)

            self._move_ground_traffic(ctx)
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
