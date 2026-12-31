import math

from traffic.actors import (
    USER_SLOT,
    RunwayConflict,
    UserActor,
    actor_has_runway,
    find_runway_conflict,
    format_runway_conflict,
    is_on_final,
    is_on_runway,
)

from flightgear.client import callsign_to_phonetic
from flightgear.models import AircraftContext, SimTelemetry
from traffic.airfield import Runway
from traffic.motion import Frame
from traffic.mover import AIAircraft

NM = 1852.0
FRAME = Frame(0.0, 0.0)
RWY = Runway(
    FRAME,
    {
        "lat": 0.0,
        "lon": 0.0,
        "heading": 0.0,
        "length_m": 3000.0,
        "displaced_threshold_m": 0.0,
    },
)


def _ctx(along_nm: float, *, on_ground: bool = False, heading: float = 0.0) -> AircraftContext:
    lat, lon = FRAME.ll(0.0, along_nm * NM)
    agl_ft = abs(along_nm) * NM * math.tan(math.radians(3.0)) * 3.28084
    return AircraftContext(
        sim=SimTelemetry(
            lat=lat,
            lon=lon,
            alt_msl=agl_ft,
            ground_elev=0.0,
            heading=heading,
            on_ground=on_ground,
            groundspeed=0.0,
            raw_callsign="USER",
            aircraft_type="Cessna 172",
        ),
        phonetic_callsign="USER",
        airport_icao="KJFK",
        airport_name="Test",
        is_towered=True,
        facilities={"TWR": 118.9},
    )


def _user(along_nm: float, *, on_ground: bool = False, **overrides) -> UserActor:
    actor = UserActor(frame=FRAME)
    actor.sync(_ctx(along_nm, on_ground=on_ground), FRAME, RWY, "00")
    for key, value in overrides.items():
        setattr(actor, key, value)
    return actor


def _ai(
    slot: int,
    callsign: str,
    along_nm: float,
    *,
    state: str = "ON_FINAL",
    on_ground: bool = False,
    cross_nm: float = 0.0,
) -> AIAircraft:
    ac = AIAircraft(
        slot_id=slot,
        callsign=callsign,
        aircraft_type="B738",
        model_path="Aircraft/B737/Models/B737.xml",
        voice_id="v",
        frame=FRAME,
        field_ft=0.0,
        state=state,
        assigned_runway="00",
    )
    ac.x = cross_nm * NM
    ac.y = along_nm * NM
    ac.heading = RWY.hdg
    ac.agl_ft = 0.0 if on_ground else abs(along_nm) * NM * math.tan(math.radians(3.0)) * 3.28084
    ac.mode = "TAXI" if on_ground else "APPROACH"
    return ac


def test_user_actor_sync_reads_telemetry():
    actor = _user(-1.5)
    assert actor.is_user is True
    assert actor.slot_id == USER_SLOT
    assert actor.assigned_runway == "00"
    assert actor.state == "ON_FINAL"
    assert actor.mode == "APPROACH"
    assert abs(actor.x) < 1.0
    assert abs(actor.y + 1.5 * NM) < 1.0
    assert is_on_final(actor, RWY)


def test_user_actor_sync_ground_states():
    holding = _user(-300 / NM, on_ground=True)
    assert holding.state == "HOLD_SHORT"
    assert not is_on_runway(holding, RWY)

    on_runway = _user(60 / NM, on_ground=True)
    assert on_runway.state == "ON_RUNWAY"
    assert is_on_runway(on_runway, RWY)


def test_runway_conflict_ignores_ai_behind_user():
    user = _user(-1.5)
    behind = _ai(1, "ABC123", -2.0)
    assert find_runway_conflict([user, behind], RWY, for_actor=user) is None
    assert actor_has_runway(user, RWY, [user, behind])


def test_runway_conflict_reports_ai_ahead():
    user = _user(-1.5)
    ahead = _ai(1, "ABC123", -1.0)
    conflict = find_runway_conflict([user, ahead], RWY, for_actor=user)
    assert conflict is not None
    assert conflict.actor is ahead
    assert conflict.kind == "final"
    assert conflict.miles == 1
    assert not actor_has_runway(user, RWY, [user, ahead])
    assert format_runway_conflict(conflict, lambda cs: cs.upper()) == (
        "traffic on 1 mile final, ABC123"
    )


def test_runway_conflict_owner_blocks():
    user = _user(-2.0)
    owner = _ai(1, "ABC123", -1.0)
    conflict = find_runway_conflict([user, owner], RWY, owner=owner.slot_id, for_actor=user)
    assert conflict is not None
    assert conflict.kind == "final"
    assert conflict.actor is owner


def test_departure_blocked_by_any_on_final():
    departure = _ai(1, "DEP1", -300 / NM, state="HOLD_SHORT", on_ground=True, cross_nm=75 / NM)
    arrival = _ai(2, "ARR1", -2.0)
    assert not is_on_runway(departure, RWY)
    conflict = find_runway_conflict([departure, arrival], RWY, for_actor=departure)
    assert conflict is not None
    assert conflict.actor is arrival


def test_on_runway_traffic_blocks_player_even_if_not_owner():
    user = _user(-1.5)
    lined_up = _ai(1, "DEP1", 60 / NM, state="LINEUP", on_ground=True)
    conflict = find_runway_conflict([user, lined_up], RWY, for_actor=user)
    assert conflict is not None
    assert conflict.actor is lined_up
    assert conflict.kind == "runway"


def test_player_on_runway_not_blocked_by_final_behind():
    user = _user(60 / NM, on_ground=True)
    behind = _ai(1, "ARR1", -2.0)
    assert find_runway_conflict([user, behind], RWY, for_actor=user) is None
    assert actor_has_runway(user, RWY, [user, behind])


def test_ahead_compares_along_track():
    ahead = _ai(1, "AHEAD", -1.0)
    behind = _ai(2, "BEHIND", -2.0)
    assert is_on_final(ahead, RWY)
    assert is_on_final(behind, RWY)
    assert find_runway_conflict([behind, ahead], RWY, for_actor=behind).actor is ahead

def test_owner_behind_on_final_does_not_block_player_ahead():
    user = _user(-1.0)
    owner = _ai(1, "BEHIND", -2.0)

    conflict = find_runway_conflict([user, owner], RWY, owner=owner.slot_id, for_actor=user)
    assert conflict is None
    assert actor_has_runway(user, RWY, [user, owner], owner=owner.slot_id)


def test_owner_ahead_on_final_blocks_player_with_final_reason():
    user = _user(-2.0)
    owner = _ai(1, "AHEAD", -1.0)

    conflict = find_runway_conflict([user, owner], RWY, owner=owner.slot_id, for_actor=user)
    assert conflict is not None
    assert conflict.actor is owner
    assert conflict.kind == "final"
    assert conflict.miles == 1
    assert not actor_has_runway(user, RWY, [user, owner], owner=owner.slot_id)


def test_runway_actor_ahead_not_blocked_by_behind_on_runway():
    ahead = _ai(1, "AHEAD", 200 / NM, state="LINEUP", on_ground=True)
    behind = _ai(2, "BEHIND", 100 / NM, state="LINEUP", on_ground=True)

    assert find_runway_conflict([ahead, behind], RWY, for_actor=ahead) is None
    conflict = find_runway_conflict([ahead, behind], RWY, for_actor=behind)
    assert conflict is not None
    assert conflict.actor is ahead


def test_runway_small_gap_is_still_a_conflict():
    ahead = _ai(1, "AHEAD", 220 / NM, state="LINEUP", on_ground=True)
    behind = _ai(2, "BEHIND", 200 / NM, state="LINEUP", on_ground=True)

    assert find_runway_conflict([ahead, behind], RWY, for_actor=ahead) is None
    conflict = find_runway_conflict([ahead, behind], RWY, for_actor=behind)
    assert conflict is not None
    assert conflict.actor is ahead


def test_user_callsign_is_not_double_phoneticized():
    """The player's callsign is stored raw so callsign_to_phonetic() speaks it once."""
    ctx = AircraftContext(sim=SimTelemetry(raw_callsign="5XPLY"),
                          phonetic_callsign="Five X-Ray Papa Lima Yankee",
                          airport_icao="KJFK", airport_name="Test", is_towered=True,
                          facilities={"TWR": 118.9},
                          runways=[{"id": "30", "lat": 0.0, "lon": 0.0, "heading": 30.0,
                                    "length_m": 3000.0, "displaced_threshold_m": 0.0}])
    user = UserActor(frame=FRAME)
    user.sync(ctx, FRAME, RWY, "30")
    assert user.callsign == "5XPLY"

    conflict = RunwayConflict(user, "runway")
    spoken = format_runway_conflict(conflict, callsign_to_phonetic)
    assert spoken == "traffic on runway, Five X-Ray Papa Lima Yankee", spoken
    assert "Foxtrot" not in spoken
