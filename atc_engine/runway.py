"""What the controller, ATIS and traffic manager must agree on."""
import time

from airports.runway_picker import pick_active_runway


class RunwayState:
    def __init__(self):
        self._icao = None
        self._rwy = None
        self._picked = 0.0
        self.traffic_reason = ""      # why the user can't use the runway ("" = free)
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
