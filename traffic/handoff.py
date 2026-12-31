"""Automatic ATC hand-offs for the user.

A controller only speaks while the user is tuned to one of its frequencies.
Ground -> Tower -> Departure -> the next field's Approach -> Tower -> Ground.
Where there is nobody to hand on to: "frequency change approved".
"""
import asyncio
import math
import time
import traceback

from airports.database import airports_near, get_airport_info
from atc_engine import recall
from atc_engine.brain import state as atc_state
from atc_engine.runway import runway_state
from config import cfg
from traffic.airfield import Runway
from traffic.motion import Frame, turn_angle
from audio.voices import atc_voice

AIRSPACE_NM = 30.0      # beyond this from a field, its approach control lets the user go
TOWER_NM = 10.0         # Approach gives an arrival to Tower here
CTAF_NM = 10.0          # non-towered destination: release to its CTAF here
_DIGITS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "niner")


def spoken_freq(mhz: float) -> str:
    whole, frac = f"{mhz:.3f}".split(".")
    frac = frac.rstrip("0") or "0"
    say = lambda s: " ".join(_DIGITS[int(c)] for c in s)
    return f"{say(whole)} decimal {say(frac)}"


def _dist_bearing(lat1, lon1, lat2, lon2):
    north = (lat2 - lat1) * 60.0
    east = (lon2 - lon1) * 60.0 * math.cos(math.radians(lat1))
    return math.hypot(north, east), math.degrees(math.atan2(east, north)) % 360.0


def _field_name(info) -> str:
    drop = {"international", "airport", "airfield", "aerodrome", "airstrip", "regional", "municipal"}
    words = [w for w in info["name"].split() if w.lower() not in drop]
    return " ".join(words) or info["icao"]


class HandoffController:
    """Lives as long as the program: it must survive TrafficManager.reset()."""

    def __init__(self, bus):
        self.bus = bus
        self._tasks: set = set()
        self._clear()

    def _clear(self):
        self.origin = None          # field the user last took off from (or is parked at)
        self.icao = None            # field whose controller is working the user
        self._released = None       # field that has already let the user go
        self._landed = False
        self._was_on_ground = None
        self._said: set = set()     # (field, role) hand-offs already given
        self._last_pos = None
        self._next_check = 0.0
        self._alt_ref = None        # (time, altitude)
        self._descending = False

    # ---------------- helpers ----------------
    def _freqs(self, icao) -> dict:
        return get_airport_info(icao).get("frequencies", {}) if icao else {}

    def _role(self, ctx, icao):
        """The controller at this field that the user is tuned to, or None."""
        tol = cfg.flightgear.freq_tolerance
        freqs = self._freqs(icao)
        for role in ("TWR", "APP", "DEP", "GND", "DEL"):
            if role in freqs and abs(ctx.sim.com1 - freqs[role]) <= tol:
                return role
        return None

    def _distance(self, ctx, icao) -> float | None:
        runways = get_airport_info(icao).get("runways")
        if not runways:
            return None
        lat = sum(r["lat"] for r in runways) / len(runways)
        lon = sum(r["lon"] for r in runways) / len(runways)
        return _dist_bearing(ctx.sim.lat, ctx.sim.lon, lat, lon)[0]

    def _transmit(self, ctx, role, text):
        freq = self._freqs(self.icao)[role]
        speaker = {"GND": "Ground", "DEL": "Delivery", "TWR": "Tower", "DEP": "Departure", "APP": "Approach"}[role]
        atc_state.radio_history.append({"role": "assistant", "content": text})
        atc_state.expect_readback = text
        atc_state.last_call, atc_state.repeats = text, 0
        recall.log("ATC", text)
        task = asyncio.create_task(
            self.bus.broadcast(freq, speaker, "ATC", text, atc_voice(speaker), to_user=True))
        self._tasks.add(task)

        def done(t):
            self._tasks.discard(t)
            if not t.cancelled() and t.exception():
                traceback.print_exception(t.exception())
        task.add_done_callback(done)
        print(f"[Handoff]: {text}")

    def _contact(self, ctx, my_role, icao, role, station):
        """Tell the user to call `role` at `icao`. False if that is no change of frequency."""
        freq = self._freqs(icao).get(role)
        if not freq or abs(freq - ctx.sim.com1) <= cfg.flightgear.freq_tolerance:
            return False
        if (icao, role) in self._said:
            return True
        name = _field_name(get_airport_info(icao))
        self._transmit(ctx, my_role,
                       f"{ctx.phonetic_callsign}, contact {name} {station} on {spoken_freq(freq)}.")
        self._said.add((icao, role))
        self.icao = icao
        return True

    def _release(self, ctx, my_role, advisory=""):
        self._transmit(ctx, my_role, f"{ctx.phonetic_callsign}, {advisory}frequency change approved.")
        self._released = self.icao

    def _next_field(self, ctx):
        """(icao, role, distance) of the field that should get the user next, or None.

        With a destination filed it is the only candidate; otherwise the nearest field ahead."""
        destination = (ctx.sim.destination or "").upper()
        for icao, lat, lon, dist in airports_near(ctx.sim.lat, ctx.sim.lon, AIRSPACE_NM):
            if icao == self.icao or (destination and icao != destination):
                continue
            if not destination and abs(turn_angle(ctx.sim.heading, _dist_bearing(
                    ctx.sim.lat, ctx.sim.lon, lat, lon)[1])) > 45.0:
                continue
            info = get_airport_info(icao)
            freqs = info["frequencies"]
            if "APP" in freqs:
                return icao, "APP", dist
            if "TWR" in freqs and self._descending and dist <= 15.0:
                return icao, "TWR", dist
            if not info["is_towered"] and info["runways"] and self._descending and dist <= CTAF_NM:
                return icao, "CTAF", dist
        return None

    def _pass_on(self, ctx, my_role, nxt):
        icao, role, _ = nxt
        if role == "CTAF":
            info = get_airport_info(icao)
            freq = info["frequencies"].get("CTAF")
            self._release(ctx, my_role,
                          f"{_field_name(info)} traffic frequency is {spoken_freq(freq)}, " if freq else "")
        else:
            self._contact(ctx, my_role, icao, role, "Approach" if role == "APP" else "Tower")

    # ---------------- called every tick ----------------
    def update(self, ctx):
        sim = ctx.sim
        now = time.monotonic()
        if self._last_pos and _dist_bearing(*self._last_pos, sim.lat, sim.lon)[0] > 10.0:
            self._clear()                                   # repositioned
        self._last_pos = (sim.lat, sim.lon)

        if self._alt_ref is None:
            self._alt_ref = (now, sim.alt_msl)
        elif now - self._alt_ref[0] >= 15.0:
            self._descending = sim.alt_msl < self._alt_ref[1] - 100.0
            self._alt_ref = (now, sim.alt_msl)

        just_landed = sim.on_ground and self._was_on_ground is False
        just_left = not sim.on_ground and self._was_on_ground is True
        self._was_on_ground = sim.on_ground
        if just_landed:
            self._landed = True
            self._said.clear()
        if just_landed or just_left:
            atc_state.taxi_cleared = False                  # that taxi-out clearance is used up
        if just_left:
            self.origin = self.icao = ctx.airport_icao
            self._released, self._landed = None, False
            self._said.clear()

        atc_state.station_icao = self.icao          # whose controller the user was last sent to
        if now < self._next_check:
            return
        self._next_check = now + 3.0

        if sim.on_ground:
            self.icao = ctx.airport_icao
            self._ground(ctx)
        else:
            self._airborne(ctx)

    def _ground(self, ctx):
        role = self._role(ctx, self.icao)
        if not role:
            return
        if role == "TWR" and self._landed and ctx.sim.groundspeed < 30.0:
            self._contact(ctx, role, self.icao, "GND", "Ground")
        elif role == "GND" and atc_state.taxi_cleared and ctx.sim.groundspeed < 3.0:
            rwy_obj = runway_state.active(ctx)
            if "lat" not in rwy_obj:
                return
            frame = Frame(rwy_obj["lat"], rwy_obj["lon"])
            rwy = Runway(frame, rwy_obj)
            along, cross = rwy.along_cross(frame.xy(ctx.sim.lat, ctx.sim.lon))
            if abs(cross) < 150.0 and -150.0 < along < rwy.length + 150.0:    # at the holding point
                self._contact(ctx, role, self.icao, "TWR", "Tower")

    def _airborne(self, ctx):
        if atc_state.clearance_type == "VFR_CIRCUITS":
            return                                          # stays with Tower
        if self.icao is None:
            self.icao = ctx.airport_icao                    # started in the air
        role = self._role(ctx, self.icao)
        if role is None:                                    # they called somebody else themselves
            role = self._role(ctx, ctx.airport_icao)
            if role is None:
                return
            self.icao = ctx.airport_icao
        if self._released == self.icao:
            return
        dist = self._distance(ctx, self.icao)
        if dist is None:
            return
        height = ctx.sim.alt_msl - (ctx.sim.ground_elev or 0.0)
        departing = self.icao == self.origin

        if role == "TWR":
            if not departing:
                return                                      # arriving: Tower keeps them
            if height < 1000.0 and dist < 3.0:
                return
            for dep in ("DEP", "APP"):
                if self._contact(ctx, role, self.icao, dep, "Departure"):
                    return
            if dist > 5.0:
                nxt = self._next_field(ctx)
                if nxt:
                    self._pass_on(ctx, role, nxt)
                else:
                    self._release(ctx, role)

        elif role in ("APP", "DEP"):
            if not departing and self._descending and dist <= TOWER_NM and height < 4000.0:
                self._contact(ctx, role, self.icao, "TWR", "Tower")
                return
            if dist < 8.0:
                return
            nxt = self._next_field(ctx)
            if nxt and nxt[2] < dist:                       # closer to the next field than this one
                self._pass_on(ctx, role, nxt)
            elif dist > AIRSPACE_NM + 2.0:
                self._release(ctx, role)
