"""Ground controller: the only thing that decides how far a taxiing aircraft may move.

Rules: (1) every aircraft owns the stretch of taxiway it has been cleared along, and nobody
else is cleared into it; (2) two routes that use a taxiway in opposite directions are never
active together: the later one waits at its gate (or the arrival isn't accepted).
"""
import math

from traffic.motion import turn_angle

LOOK_M = 90.0         # how far ahead a clearance reaches
STEP_M = 5.0
USER_SIZE = 20.0


def spacing(a, b, moving=True):
    """Centre-to-centre distance needed: more for big aircraft, less past one parked on its stand."""
    return a + b + 8.0 if moving else (a + b) * 0.6


def _samples(path, s0, s1, step=STEP_M):
    n = max(1, int((s1 - s0) / step) + 1)
    return [path.point(s0 + (s1 - s0) * i / n) for i in range(n + 1)]


class GroundController:
    def __init__(self):
        self.routes = {}          # slot -> (path, end distance)
        self.user_xy: tuple[float, float] | None = None

    def register(self, ac, path, end_s=None):
        self.routes[ac.slot_id] = (path, path.length if end_s is None else end_s)

    def remove(self, slot_id):
        self.routes.pop(slot_id, None)

    def opposes(self, path, end_s, me, aircraft) -> bool:
        """True if this route meets an active one head-on."""
        mine = [(path.point(s), path.heading(s)) for s in range(0, int(end_s), 10)]
        for sid, (other, _) in self.routes.items():
            o = aircraft.get(sid)
            if sid == me or o is None:
                continue
            start = o.s if o.path is other else 0.0
            for s in range(int(start), int(other.length), 10):
                q, h = other.point(s), other.heading(s)
                if any(math.dist(p, q) < 30.0 and abs(turn_angle(h, g)) > 135 for p, g in mine):
                    return True
        return False

    def _claim(self, ac):
        """(points, size, moving) that an aircraft on the ground currently owns."""
        if ac.mode == "TAXI" and ac.granted > ac.s:
            return [(ac.x, ac.y)] + _samples(ac.path, ac.s, ac.granted), ac.perf.size, True
        return [(ac.x, ac.y)], ac.perf.size, ac.mode == "TAXI" and ac.state != "PARKED"

    def _blocker(self, ac, p, claims):
        """Slot of whoever stops this aircraft being cleared to p, or None (0 is the user)."""
        here = (ac.x, ac.y)
        for sid, (points, size, moving) in claims.items():
            if sid == ac.slot_id:
                continue
            radius = spacing(ac.perf.size, size, moving)
            if ac.squeeze and sid:                  # never closer than the two hulls
                radius = min(radius, ac.perf.size + size)
            for q in points:
                d = math.dist(p, q)
                if d < radius and d < math.dist(here, q) + 0.5:   # moving away is always allowed
                    return sid
        return None

    @staticmethod
    def _queued_ahead(o, path) -> bool:
        """A departure waiting on this route, facing our way: we line up behind it, it isn't an obstacle."""
        if o.state not in ("TAXI_OUT", "HOLD_SHORT"):
            return False
        s = path.nearest_s((o.x, o.y))
        return math.dist(path.point(s), (o.x, o.y)) < 20.0 and abs(turn_angle(path.heading(s), o.heading)) < 45.0

    def sits_on(self, path, size, aircraft) -> bool:
        """True if a stationary aircraft (or the user) is standing on this route."""
        still = [(q, spacing(size, o.perf.size, False) + 8.0) for o in aircraft.values()
                 if o.on_ground and o.v < 0.5 and not self._queued_ahead(o, path)
                 for q in [(o.x, o.y)]]
        for sid, (route, _) in self.routes.items():
            o = aircraft.get(sid)                  # cleared to push but not there yet
            if o is not None and o.path is not route and o.state not in ("ON_FINAL", "LANDING_ROLL"):
                still.append((route.point(0.0), spacing(size, o.perf.size) + 4.0))
        if self.user_xy:
            still.append((self.user_xy, spacing(size, USER_SIZE)))
        return any(math.dist(p, q) < r for p in _samples(path, 0.0, path.length, 10.0) for q, r in still)

    def _claims(self, aircraft):
        claims = {sid: self._claim(a) for sid, a in aircraft.items()
                  if a.on_ground and a.mode not in ("TAKEOFF", "ROLLOUT", "APPROACH")}
        if self.user_xy:
            claims[0] = ([self.user_xy], USER_SIZE, True)
        return claims

    def clear_to_start(self, ac, push, taxi, aircraft) -> bool:
        """May this aircraft leave its stand? The whole push area (or first metres of taxi) must be
        free, and nobody already cleared may be about to drive through it."""
        area = _samples(push, 0.0, push.length) if push else _samples(taxi, 0.0, min(60.0, taxi.length))
        claims = self._claims(aircraft)
        if any(self._blocker(ac, p, claims) is not None for p in area):
            return False
        for sid, (path, end) in self.routes.items():
            o = aircraft.get(sid)
            if o is None or sid == ac.slot_id:
                continue
            start = o.s if o.path is path else 0.0
            # an arrival still has to reach its gate, so its whole route counts
            reach = path.length if o.state in ("ON_FINAL", "LANDING_ROLL", "TAXI_IN") else (min(end, start + 250.0) if o.path is path else end)
            ahead = _samples(path, start, max(start, reach))
            if any(math.dist(p, q) < spacing(ac.perf.size, o.perf.size) for p in area for q in ahead):
                return False
        return True

    def update(self, aircraft):
        claims = self._claims(aircraft)
        # aircraft already moving keep priority over those just starting
        for ac in sorted(aircraft.values(), key=lambda a: (a.v <= 0.1, a.slot_id)):
            if ac.mode != "TAXI":
                continue
            end = ac.path.length if ac.hold_s is None else ac.hold_s
            limit = min(end, ac.s + LOOK_M)
            ac.granted = max(ac.granted, ac.s)
            ac.blocker = None
            while ac.granted < limit - 0.01:
                nxt = min(limit, ac.granted + STEP_M)
                who = self._blocker(ac, ac.path.point(nxt), claims)
                if who is not None:
                    ac.blocker = who
                    break
                ac.granted = nxt
            claims[ac.slot_id] = self._claim(ac)
            ac.block_s = ac.granted if ac.granted < end - 0.5 else None
