"""What the controller, ATIS and traffic manager must agree on."""
import time

from airports.runway_picker import pick_active_runway


class RunwayState:
    def __init__(self):
        self._icao = None
        self._rwy = None
        self._picked = 0.0
        self.traffic_reason = ""      # why the user can't use the runway ("" = free)
        self.departure_block = ""     # why the user can't depart yet, queue included ("" = their turn)
        self.user_ready_at: float | None = None     # when the user joined the departure queue
        self.user_wants = "takeoff"   # what they asked for: takeoff, backtrack or line up
        self.user_needs_backtrack = False   # too little runway ahead of where they are waiting
        self.user_hold_name = ""      # the runway end the user is waiting at, e.g. "12" while 30 is in use
        self.user_wants_landing = False    # they have asked to come back
        self.user_priority = False    # emergency: ahead of everybody
        self.sequence_note = ""       # what the user has been told about their place in the queue

    def active(self, ctx) -> dict:
        now = time.monotonic()
        if self._rwy is None or self._icao != ctx.airport_icao or now - self._picked > 600.0:
            self._rwy = pick_active_runway(ctx.runways, ctx.sim.wind_dir, ctx.sim.wind_kts)
            self._icao, self._picked = ctx.airport_icao, now
        return self._rwy

    def set(self, ctx, rwy: dict):
        """The user asked for another runway and was given it."""
        self._icao, self._rwy, self._picked = ctx.airport_icao, rwy, time.monotonic()


runway_state = RunwayState()


def reciprocal(ident) -> str:
    """'30' -> '12', '17L' -> '35R'."""
    number = "".join(ch for ch in str(ident) if ch.isdigit())
    if not number:
        return str(ident)
    side = str(ident)[len(number):].upper()
    return f"{(int(number) + 17) % 36 + 1:02d}" + {"L": "R", "R": "L"}.get(side, side)
