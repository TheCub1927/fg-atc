"""One authority for the runway. It plans timed slots for everyone, the user included.

It knows nothing about radios or FlightGear: it is told who wants the runway and when, and
answers who may use it now. Times are in seconds. Arrivals are ordered by when they will
get here; departures fill the gaps in the order they became ready.
"""
from dataclasses import dataclass

USER = 0

MARGIN = 20.0            # a departure must be airborne this long before the next arrival
LANDING_TIME = 100.0     # touchdown to clear of the runway
ARRIVAL_GAP = 130.0      # minimum time between two arrivals: long runway, slow to vacate
DEPARTURE_GAP = 40.0
HEAVY_WAKE = 120.0
CLEAR_TO_LAND_AT = 100.0  # an arrival further out than this is told to continue


@dataclass
class Arrival:
    key: int
    name: str
    eta: float                  # seconds to the threshold
    priority: bool = False      # emergency: goes ahead of everybody


@dataclass
class Departure:
    key: int
    name: str
    ready_since: float
    run_time: float             # from "line up" until airborne
    in_front: bool = False      # physically ahead in the line, so it has to go first
    heavy: bool = False


class Tower:
    def __init__(self):
        self.now = 0.0
        self.arrivals: list[Arrival] = []
        self.departures: list[Departure] = []
        self.occupants: dict[int, tuple[str, float]] = {}   # key -> (name, seconds until clear)
        self.plan: dict[int, float] = {}                    # departure key -> seconds until its slot
        self.last_departure = -1e9
        self.last_departure_heavy = False

    def update(self, now: float, arrivals, departures, occupants):
        self.now = now
        self.arrivals = sorted(arrivals, key=lambda a: (not a.priority, a.eta))
        self.departures = sorted(departures, key=lambda d: (not d.in_front, d.ready_since))
        self.occupants = dict(occupants)
        self._schedule()

    def departed(self, heavy: bool):
        self.last_departure, self.last_departure_heavy = self.now, heavy

    def _wake_wait(self) -> float:
        gap = HEAVY_WAKE if self.last_departure_heavy else DEPARTURE_GAP
        return max(0.0, self.last_departure + gap - self.now)

    def _schedule(self):
        """Give every waiting departure the first gap it fits in, in queue order."""
        free = max((left for _, left in self.occupants.values()), default=0.0)
        free = max(free, self._wake_wait())
        self.plan = {}
        for d in self.departures:
            start = free
            for a in sorted(self.arrivals, key=lambda a: a.eta):
                if a.priority or start + d.run_time + MARGIN > a.eta:
                    start = max(start, a.eta + LANDING_TIME)     # doesn't fit in front: go behind
                else:
                    break
            self.plan[d.key] = start
            free = start + d.run_time + (HEAVY_WAKE - d.run_time if d.heavy else DEPARTURE_GAP)

    # ---- departures
    def departure_hold(self, key: int) -> str:
        """'' if this departure may enter the runway now, otherwise why not."""
        others = {k: v for k, v in self.occupants.items() if k != key}
        if others:
            return f"traffic on the runway, {next(iter(others.values()))[0]}"
        if self.plan.get(key, 1e9) <= 0.5:
            return ""
        me = next((d for d in self.departures if d.key == key), None)
        run = me.run_time if me else 80.0
        blocking = next((a for a in self.arrivals if a.priority or run + MARGIN > a.eta), None)
        if blocking:
            miles = max(1, round(blocking.eta / 30.0))
            return f"landing traffic about {miles} miles out, {blocking.name}"
        if self._wake_wait() > 0:
            return "wake turbulence" if self.last_departure_heavy else "departure spacing"
        ahead = [d for d in self.departures if d.key != key and self.plan[d.key] < self.plan.get(key, 1e9)]
        if ahead:
            return f"number {len(ahead) + 1} for departure behind the {ahead[0].name}"
        return "landing traffic"

    def still_safe(self, key: int, time_to_airborne: float = 70.0) -> bool:
        """For an aircraft already lined up: is there still time to start the takeoff roll?"""
        return (not any(k != key for k in self.occupants)
                and not any(a.eta < time_to_airborne for a in self.arrivals))

    # ---- arrivals
    def landing_hold(self, key: int) -> str:
        """'' if this arrival may be cleared to land now, otherwise why not."""
        me = next((a for a in self.arrivals if a.key == key), None)
        others = [v for k, v in self.occupants.items() if k != key]
        if others:
            return f"traffic on the runway, {others[0][0]}"
        if me is None:
            return ""
        ahead = self.arrivals[:self.arrivals.index(me)]
        if ahead:
            return f"number {len(ahead) + 1} behind the {ahead[-1].name}"
        return ""

    def must_go_around(self, key: int) -> bool:
        me = next((a for a in self.arrivals if a.key == key), None)
        return bool(me and me.eta < 15.0 and self.landing_hold(key))

    def room_for_arrival(self, eta: float) -> bool:
        """Would a new arrival due in `eta` seconds fit without squeezing anyone?"""
        if any(a.priority for a in self.arrivals):
            return False
        if any(abs(a.eta - eta) < ARRIVAL_GAP for a in self.arrivals):
            return False
        # departures that have been promised a slot keep it
        return not any(self.plan[d.key] < eta + MARGIN and self.plan[d.key] + d.run_time + MARGIN > eta
                       for d in self.departures)
