"""Common traffic-actor view and runway helpers.

AI aircraft are simulated (paths, taxi, rollout). The player is observed from
FlightGear telemetry. Both are normalized into a TrafficActor so runway and
queue decisions can treat them the same way without player-specific branches.
"""
from dataclasses import dataclass
import math
from typing import Iterable, Protocol, Sequence

from traffic.airfield import Runway
from traffic.classes import CLASSES, Perf
from traffic.motion import Frame, turn_angle
from flightgear.models import AircraftContext

NM = 1852.0
USER_SLOT = 0


class TrafficActor(Protocol):
    """The decision-relevant subset of an AI or player aircraft."""

    slot_id: int
    callsign: str
    perf: Perf
    frame: Frame
    x: float
    y: float
    heading: float
    agl_ft: float
    on_ground: bool
    state: str
    mode: str
    assigned_runway: str
    queued_at: float
    is_user: bool


@dataclass
class UserActor:
    """Telemetry-backed player actor. No motion/path simulation."""

    frame: Frame
    callsign: str = ""
    perf: Perf = CLASSES["light"]
    slot_id: int = USER_SLOT
    x: float = 0.0
    y: float = 0.0
    heading: float = 0.0
    agl_ft: float = 0.0
    on_ground: bool = True
    state: str = "PARKED"
    mode: str = "IDLE"
    assigned_runway: str = ""
    queued_at: float = 0.0
    is_user: bool = True

    def sync(self, ctx: AircraftContext, frame: Frame, rwy: Runway, runway_id: str) -> None:
        self.frame = frame
        # Store the RAW callsign (matching AI aircraft) so call sites that apply
        # callsign_to_phonetic() are not double-phoneticized. The phonetic form
        # is produced at the speaker, not stored here.
        self.callsign = ctx.sim.raw_callsign or ctx.phonetic_callsign
        self.assigned_runway = str(runway_id)
        self.x, self.y = frame.xy(ctx.sim.lat, ctx.sim.lon)
        self.heading = float(ctx.sim.heading)
        self.agl_ft = max(0.0, float(ctx.sim.alt_msl) - float(ctx.sim.ground_elev or 0.0))
        self.on_ground = bool(ctx.sim.on_ground)
        self._update_state(rwy)

    def _update_state(self, rwy: Runway) -> None:
        if self.on_ground:
            if is_on_runway(self, rwy):
                self.state, self.mode = "ON_RUNWAY", "TAXI"
            elif abs(cross_track(self, rwy)) <= 250.0 and -300.0 <= along_track(self, rwy) <= rwy.length:
                self.state, self.mode = "HOLD_SHORT", "TAXI"
            else:
                self.state, self.mode = "TAXI_OUT", "TAXI"
            return
        if is_on_runway(self, rwy):
            self.state, self.mode = "LANDING_ROLL", "ROLLOUT"
        elif is_on_final(self, rwy):
            self.state, self.mode = "ON_FINAL", "APPROACH"
        else:
            self.state, self.mode = "ENROUTE", "APPROACH"


def along_track(actor: TrafficActor, rwy: Runway) -> float:
    return rwy.along_cross((actor.x, actor.y))[0]


def cross_track(actor: TrafficActor, rwy: Runway) -> float:
    return rwy.along_cross((actor.x, actor.y))[1]


def is_on_runway(actor: TrafficActor, rwy: Runway, half_width: float = 60.0) -> bool:
    along, cross = rwy.along_cross((actor.x, actor.y))
    return -30.0 <= along <= rwy.length + 30.0 and abs(cross) <= half_width


def is_on_final(
    actor: TrafficActor,
    rwy: Runway,
    *,
    max_nm: float = 8.0,
    max_height_ft: float = 2500.0,
    cross_tol: float = 200.0,
    heading_tol: float = 30.0,
) -> bool:
    if actor.on_ground or is_on_runway(actor, rwy):
        return False
    along, cross = rwy.along_cross((actor.x, actor.y))
    if not (-max_nm * NM < along < rwy.length) or abs(cross) > cross_tol:
        return False
    if actor.agl_ft > max_height_ft:
        return False
    return abs(turn_angle(actor.heading, rwy.hdg)) <= heading_tol


def is_ahead(a: TrafficActor, b: TrafficActor, rwy: Runway, margin: float = 50.0) -> bool:
    return along_track(a, rwy) > along_track(b, rwy) + margin


@dataclass(frozen=True)
class RunwayConflict:
    actor: TrafficActor
    kind: str  # "runway" | "final"
    miles: int | None = None


def _conflict_for(actor: TrafficActor, rwy: Runway) -> RunwayConflict:
    if is_on_runway(actor, rwy):
        return RunwayConflict(actor, "runway")
    if is_on_final(actor, rwy, max_nm=8.0):
        miles = max(1, round(math.dist((actor.x, actor.y), rwy.at(0.0)) / NM))
        return RunwayConflict(actor, "final", miles)
    return RunwayConflict(actor, "runway")


def _owner_blocks(owner: TrafficActor, for_actor: TrafficActor | None, rwy: Runway) -> bool:
    """Whether an owner ahead of the requester reserves the runway for it.

    An owner that is behind the requester on final (or on the runway behind it)
    must not hold up closer traffic; it will lose priority when it next tries to
    lock the runway.
    """
    if for_actor is None:
        return True
    if not is_ahead(owner, for_actor, rwy, margin=0.0):
        return False
    return is_on_runway(owner, rwy) or is_on_final(owner, rwy)


def find_runway_conflict(
    actors: Sequence[TrafficActor],
    rwy: Runway,
    *,
    owner: int | None = None,
    for_actor: TrafficActor | None = None,
    final_nm: float = 4.0,
) -> RunwayConflict | None:
    """Return the actor blocking `for_actor`, if any.

    For an actor already on final, only traffic ahead blocks it. For a ground
    actor, any on-final traffic within `final_nm` blocks it. The owner/reservation
    blocks the requester only when it is ahead and actually using the runway.
    """
    if owner is not None:
        owner_ac = next((a for a in actors if a.slot_id == owner), None)
        if owner_ac is not None and (for_actor is None or owner_ac.slot_id != for_actor.slot_id):
            if _owner_blocks(owner_ac, for_actor, rwy):
                return _conflict_for(owner_ac, rwy)

    if for_actor is not None and is_on_runway(for_actor, rwy):
        on_runway = [a for a in actors if a is not for_actor
                     and is_on_runway(a, rwy)
                     and is_ahead(a, for_actor, rwy, margin=0.0)]
        if not on_runway:
            return None
        ac = max(on_runway, key=lambda a: along_track(a, rwy))
        return RunwayConflict(ac, "runway")

    on_runway = [a for a in actors if a is not for_actor and is_on_runway(a, rwy)]
    if on_runway:
        ac = max(on_runway, key=lambda a: along_track(a, rwy))
        return RunwayConflict(ac, "runway")

    candidates = [a for a in actors if a is not for_actor
                  and is_on_final(a, rwy, max_nm=final_nm)]
    if for_actor is not None and is_on_final(for_actor, rwy):
        candidates = [a for a in candidates if is_ahead(a, for_actor, rwy)]
    if not candidates:
        return None

    ac = max(candidates, key=lambda a: along_track(a, rwy))
    miles = max(1, round(math.dist((ac.x, ac.y), rwy.at(0.0)) / NM))
    return RunwayConflict(ac, "final", miles)


def format_runway_conflict(
    conflict: RunwayConflict | None,
    formatter=lambda callsign: callsign,
) -> str:
    if conflict is None:
        return ""
    if conflict.kind == "runway":
        return f"traffic on runway, {formatter(conflict.actor.callsign)}"
    return f"traffic on {conflict.miles} mile final, {formatter(conflict.actor.callsign)}"


def actor_has_runway(
    actor: TrafficActor,
    rwy: Runway,
    actors: Iterable[TrafficActor],
    *,
    owner: int | None = None,
    cleared: bool = False,
) -> bool:
    if cleared or owner == actor.slot_id:
        return True
    return find_runway_conflict(list(actors), rwy, owner=owner, for_actor=actor) is None