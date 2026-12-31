"""A scripted pilot: talks to your real brain.py and rules.py, taxis, and flies circuits."""
import math
import re

from airports import taxi_router  # noqa: F401  (imported after the groundnet path is patched)
from traffic.airfield import Airfield, Runway
from traffic.classes import CLASSES
from traffic.motion import Frame, add, bearing, turn_angle, unit

CS = "Five X-ray Alpha Bravo Charlie"
GND, TWR = 121.7, 118.1
WORDS = {"zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
         "six": "6", "seven": "7", "eight": "8", "niner": "9"}


class Pilot:
    def __init__(self, brain, graph, runways, rng, ctx_for, inbox, note, problem, clock, acs, towered):
        self.brain, self.graph, self.runways, self.rng = brain, graph, runways, rng
        self.ctx_for, self.inbox, self.note, self.problem = ctx_for, inbox, note, problem
        self.clock, self.acs, self.towered = clock, acs, towered
        self.frame = Frame(runways[0]["lat"], runways[0]["lon"])
        self.field = Airfield(graph, self.frame, runways)
        self.circuits = self.go_arounds = 0
        self.stand = rng.choice(graph["parking"])
        self.xy = self.frame.xy(self.stand["lat"], self.stand["lon"])
        self.hdg, self.v, self.agl, self.role = 0.0, 0.0, 0.0, "GND"
        self.ident = None                        # runway named in the latest clearance
        self.script = self.fly()

    # ---- what the sim sees
    def telemetry(self):
        lat, lon = self.frame.ll(*self.xy)
        return dict(lat=lat, lon=lon, heading=self.hdg, groundspeed=self.v / 0.514444, on_ground=self.agl <= 0,
                    com1=GND if self.role == "GND" else TWR)

    def step(self):
        next(self.script)

    # ---- radio
    def say(self, text):
        self.note(f"[pilot] {text}")
        reply = self.brain.process_transmission(f"{CS}, {text}", self.ctx_for(self.role))
        if reply:
            self.note(f"[atc to pilot] {reply}")
            self.hear_runway(reply)
            if not self.towered:
                self.problem("pilot", "ctaf", f"a controller answered at a non-towered field: {reply}")
        elif reply is None:
            self.problem("pilot", "none", f"no reply object for '{text}'")
        return reply or ""

    def hear_runway(self, text):
        spoken = re.sub(r"[a-z]+", lambda m: WORDS.get(m[0], m[0]), text.lower())
        found = re.search(r"runway\s+(\d)\s?(\d)", spoken)
        if found and re.search(r"cleared|line up|taxi|downwind|approved", spoken):
            self.ident = found[1] + found[2]

    def read_back(self, clearance):
        answer = self.say(clearance.replace(CS + ",", "").strip())
        if "negative" in answer:
            self.problem("pilot", "readback", f"exact readback rejected: {answer}")

    def heard(self, pattern):
        """First unprompted transmission to us matching pattern, else ''."""
        while self.inbox:
            text = self.inbox.pop(0)
            self.note(f"[atc to pilot] {text}")
            self.hear_runway(text)
            if re.search(pattern, text):
                return text
        return ""

    # ---- movement (one call = 0.5 s)
    def runway(self):
        rwy = next((r for r in self.runways if str(r["id"]) == self.ident), None)
        return Runway(self.frame, rwy or self.brain.state.assigned["runway_obj"])

    def traffic_ahead(self, path, s):
        """An aircraft standing on the next 40 m of our route. One parked beside it is passed."""
        for a in self.acs():
            q = self.frame.xy(a.lat, a.lon)
            if a.on_ground and any(math.dist(path.point(s + d), q) < a.perf.size + 8 for d in (10, 20, 30, 40)) \
                    and math.dist(path.point(s + 40), q) < math.dist(self.xy, q) + 40:
                return a
        return None

    def follow(self, path, stop, speed=5.0):
        s, waited = path.nearest_s(self.xy), 0.0
        while s < stop - 1.0:
            self.hdg = path.heading(s)
            other = self.traffic_ahead(path, s)
            if other:
                self.v, waited = 0.0, waited + 0.5
                if waited > 600:
                    self.problem("pilot", "blocked", f"pilot blocked on the taxiway for 10 minutes behind {other.callsign} "
                                                 f"({other.state}, waiting for {'you' if other.blocker == 0 else other.blocker})")
                    break
            else:
                self.v, waited = speed, 0.0
                s = min(stop, s + speed * 0.5)
                self.xy = path.point(s)
            yield
        self.v = 0.0

    def goto(self, point, speed, agl=None, until=None):
        start, total = self.agl, max(1.0, math.dist(self.xy, point))
        while math.dist(self.xy, point) > speed * 0.5:
            self.hdg, self.v = bearing(self.xy, point), speed
            self.xy = add(self.xy, unit(self.hdg), speed * 0.5)
            if agl is not None:
                self.agl = agl + (start - agl) * min(1.0, math.dist(self.xy, point) / total)
            yield
            if until and until():
                return

    def wait(self, seconds):
        for _ in range(int(seconds * 2)):
            yield

    def check_runway(self, what):
        rwy = self.runway()
        for a in self.acs():
            if a.on_ground and rwy.contains(self.frame.xy(a.lat, a.lon), 40.0):
                self.problem("pilot", f"{what} {a.slot_id}",
                             f"pilot cleared to {what} while {a.callsign} ({a.state}) is on the runway")

    # ---- the flight
    def fly(self):
        while True:
            yield from self.wait(self.rng.uniform(30, 180))
            yield from self.one_flight()

    def one_flight(self):
        self.role, self.ident, self.agl = "GND", None, 0.0
        reply = self.say("request taxi for circuits, left closed traffic, information Alpha")
        if self.towered:
            if "taxi to" not in reply:
                self.problem("pilot", "taxi", f"taxi request got: {reply or 'silence'}")
                return
            self.read_back(reply)
        rwy = self.runway()
        plans = self.field.plan_departures(self.stand, rwy, CLASSES["light"])
        for stand in self.rng.sample(self.graph["parking"], len(self.graph["parking"])):
            if plans:
                break                               # some stands have no way out: start from another
            self.note(f"[pilot] no route from {self.stand['name']}, moving to {stand['name']}")
            self.stand, self.xy = stand, self.frame.xy(stand["lat"], stand["lon"])
            plans = self.field.plan_departures(stand, rwy, CLASSES["light"])
        if not plans:
            self.problem("pilot", "route", f"no route from {self.stand['name']} to runway")
            return
        _, path, hold_s, _ = plans[0]
        yield from self.follow(path, hold_s)

        self.role = "TWR"
        yield from self.wait(5)
        reply = self.say("holding short, ready for departure")
        if self.towered:
            since = self.clock()
            while "cleared for takeoff" not in reply:
                if "line up" in reply:
                    self.read_back(reply)
                    yield from self.follow(path, path.length, 7.0)
                    yield from self.wait(5)
                    reply = self.say("ready for departure")
                    continue
                reply = self.heard("cleared for takeoff|line up")
                if self.clock() - since > 900:
                    self.problem("pilot", "takeoff", "no takeoff clearance in 15 minutes")
                    return
                yield
            self.read_back(reply)
        rwy = self.runway()
        if self.towered:
            self.check_runway("take off")
        yield from self.follow(path, path.length, 7.0)

        side = -1500.0                            # left circuit
        along = max(0.0, rwy.along_cross(self.xy)[0])
        self.xy, self.hdg = rwy.at(along), rwy.hdg
        yield from self.goto(rwy.at(along + 700), 25.0)
        self.agl = 1.0
        yield from self.goto(rwy.at(rwy.length + 900), 40.0, agl=700)
        while True:
            yield from self.goto(rwy.at(rwy.length + 900, side), 40.0, agl=1000)
            self.hdg = (rwy.hdg + 180) % 360
            self.say("left downwind")
            # carry on downwind to the base point, or further if told to extend
            extend = "extend downwind" in " ".join(self.inbox).lower()
            yield from self.goto(rwy.at(-2500, side), 40.0)
            if extend or "extend downwind" in " ".join(self.inbox).lower():
                base = False
                for extra in range(1, 9):
                    if self.heard("turn base"):
                        base = True
                        break
                    yield from self.goto(rwy.at(-2500 - 500 * extra, side), 40.0,
                                         until=lambda: any("turn base" in t for t in self.inbox))
                if not base and not self.heard("turn base"):
                    self.problem("pilot", "base", "told to extend downwind but never called base")
            yield from self.goto(rwy.at(self.along_now(rwy)), 40.0, agl=500)
            reply = self.say("final")
            if (yield from self.final(rwy, reply)):
                break
            self.go_arounds += 1
            self.brain.state.landing_cleared = False
            self.say("going around")
            yield from self.goto(rwy.at(rwy.length + 900), 40.0, agl=1000)

        yield from self.roll_out(rwy)
        self.circuits += 1

    def along_now(self, rwy):
        return min(-1500.0, rwy.along_cross(self.xy)[0])

    def final(self, rwy, reply):
        cleared = "cleared to land" in reply
        if cleared:
            self.read_back(reply)
        while rwy.along_cross(self.xy)[0] < -30:
            text = self.heard("cleared to land|go around")
            if "go around" in text:
                return False
            if text:
                cleared = True
                self.read_back(text)
            if not cleared and self.towered and rwy.along_cross(self.xy)[0] > -500:
                if not any(rwy.contains(self.frame.xy(a.lat, a.lon), 40.0) or a.state == "ON_FINAL"
                           for a in self.acs()):
                    self.problem("pilot", "landing", "no landing clearance with the runway and approach empty")
                return False
            self.hdg, self.v = rwy.hdg, 32.0
            self.xy = add(self.xy, unit(rwy.hdg), 16.0)
            self.agl = max(1.0, -rwy.along_cross(self.xy)[0] * 0.17)
            yield
        if self.towered:
            self.check_runway("land")
        return True

    def roll_out(self, rwy):
        self.agl = 0.0
        for stand in self.rng.sample(self.graph["parking"], len(self.graph["parking"])):
            plans = self.field.plan_arrivals(rwy, stand, CLASSES["light"])
            if plans:
                break
        if not plans:
            self.problem("pilot", "exit", f"no way off the runway to {stand['name']}")
            return
        path, turnoff = plans[0]
        yield from self.goto(rwy.at(turnoff), 15.0)
        s = 0.0
        while s < path.length and abs(rwy.along_cross(self.xy)[1]) <= 80.0:
            s += 3.0
            self.xy, self.hdg, self.v = path.point(s), path.heading(min(s, path.length)), 6.0
            yield
        self.v, self.role = 0.0, "GND"
        reply = self.say("runway vacated, request taxi to parking")
        if self.towered and "taxi to" not in reply:
            self.problem("pilot", "vacated", f"vacated call got: {reply or 'silence'}")
        yield from self.follow(path, path.length)
        self.stand, self.xy = stand, self.frame.xy(stand["lat"], stand["lon"])
        self.brain.state.has_departed = False
