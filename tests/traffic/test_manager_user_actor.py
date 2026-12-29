import math
import types

import pytest

from audio.radio_bus import FrequencyBus
from flightgear.models import AircraftContext, SimTelemetry
from traffic.actors import UserActor
from traffic.classes import CLASSES
from traffic.airfield import Runway
from traffic import manager
from traffic.manager import TrafficManager
from traffic.motion import Frame
from traffic.mover import AIAircraft
from atc_engine.brain import state as atc_state
from atc_engine.runway import runway_state

NM = 1852.0
FRAME = Frame(0.0, 0.0)
RWY_OBJ = {
    "id": "00",
    "lat": 0.0,
    "lon": 0.0,
    "heading": 0.0,
    "length_m": 3000.0,
    "displaced_threshold_m": 0.0,
}
RWY = Runway(FRAME, RWY_OBJ)


@pytest.fixture(autouse=True)
def _reset_runway_state():
    runway_state._rwy = None
    runway_state._icao = None
    runway_state._picked = 0.0
    yield
    runway_state._rwy = None
    runway_state._icao = None
    runway_state._picked = 0.0


def _manager():
    bus = FrequencyBus(play_clip_fn=lambda *a, **k: None, stop_clip_fn=lambda: None)
    return TrafficManager(bus)


def _ctx(along_nm: float, *, on_ground: bool = False, heading: float = 0.0,
         com1: float = 0.0, aircraft_type: str = "Cessna 172") -> AircraftContext:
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
            aircraft_type=aircraft_type,
            com1=com1,
            wind_dir=0,
            wind_kts=0,
        ),
        phonetic_callsign="USER",
        airport_icao="KJFK",
        airport_name="Test",
        is_towered=True,
        facilities={"TWR": 118.9},
        runways=[RWY_OBJ],
    )


def _ai(slot: int, callsign: str, along_nm: float, *, state: str = "ON_FINAL",
        on_ground: bool = False, cross_nm: float = 0.0) -> AIAircraft:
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


def _player(along_nm: float, **overrides) -> UserActor:
    actor = UserActor(frame=FRAME)
    actor.sync(_ctx(along_nm), FRAME, RWY, "00")
    for key, value in overrides.items():
        setattr(actor, key, value)
    return actor


def test_sync_user_uses_active_runway():
    m = _manager()
    ctx = _ctx(-1.5)
    runway_state.set(ctx, RWY_OBJ)

    synced = m._sync_user(ctx)
    assert synced is not None
    rwy, _ = synced
    assert m.user is not None
    assert m.user.assigned_runway == "00"
    assert m.user.state == "ON_FINAL"
    assert rwy is RWY or m.user.y == -1.5 * NM


def test_user_runway_reason_ignores_ai_behind_player():
    m = _manager()
    ctx = _ctx(-1.5)
    m.user = _player(-1.5)
    m.aircraft[1] = _ai(1, "ABC123", -2.0)

    assert m._user_runway_reason(RWY) == ""


def test_user_runway_reason_reports_ai_ahead_player():
    m = _manager()
    m.user = _player(-1.5)
    m.aircraft[1] = _ai(1, "ABC123", -1.0)

    reason = m._user_runway_reason(RWY)
    assert "final" in reason
    assert "Alpha Bravo Charlie One Two Three" in reason


def test_ai_behind_player_cannot_lock_runway():
    m = _manager()
    ctx = _ctx(-1.5)
    m.user = _player(-1.5)
    behind = _ai(1, "ABC123", -2.0)

    assert m._try_lock_runway(behind, ctx, RWY) is False
    assert m._runway_owner is None


def test_ai_ahead_player_can_lock_runway():
    m = _manager()
    ctx = _ctx(-1.5)
    m.user = _player(-1.5)
    ahead = _ai(1, "ABC123", -1.0)

    assert m._try_lock_runway(ahead, ctx, RWY) is True
    assert m._runway_owner == ahead.slot_id


def test_ground_departure_waits_for_player_final():
    m = _manager()
    ctx = _ctx(-1.5)
    m.user = _player(-1.5)
    departure = _ai(1, "DEP1", -300 / NM, state="HOLD_SHORT", on_ground=True, cross_nm=75 / NM)

    assert m._try_lock_runway(departure, ctx, RWY) is False


def test_prompt_summary_includes_player():
    m = _manager()
    m.user = _player(-1.5)

    summary = m.get_prompt_traffic_summary(_ctx(-1.5))
    assert "YOU (player" in summary
    assert "ON_FINAL" in summary


def test_sequence_user_ignores_ai_behind_player(monkeypatch):
    m = _manager()
    ctx = _ctx(-1.0, com1=m._get_freq(_ctx(-1.0), "TWR"))
    m.user = _player(-1.0)
    m.aircraft[1] = _ai(1, "BEHIND", -2.0)
    atc_state.identified = True
    monkeypatch.setattr(manager, "detect_circuit_leg", lambda *a, **k: "DOWNWIND")

    m._sequence_user(ctx, RWY_OBJ)

    assert m._sequence is None
    assert runway_state.sequence_note == ""


def test_sequence_user_uses_ahead_final(monkeypatch):
    m = _manager()
    ctx = _ctx(-1.0, com1=m._get_freq(_ctx(-1.0), "TWR"))
    m.user = _player(-1.0)
    ahead = _ai(1, "AHEAD", -0.5)
    behind = _ai(2, "BEHIND", -2.0)
    m.aircraft[1] = ahead
    m.aircraft[2] = behind
    runway_state.sequence_note = ""
    atc_state.identified = True
    monkeypatch.setattr(manager, "detect_circuit_leg", lambda *a, **k: "DOWNWIND")
    sent = []
    monkeypatch.setattr(m, "_tell_user", lambda ctx, text: sent.append(text))

    m._sequence_user(ctx, RWY_OBJ)

    assert m._sequence == ahead.slot_id
    assert "number two" in runway_state.sequence_note
    assert "number three" not in runway_state.sequence_note
    assert any("number two" in text for text in sent)


def test_departure_behind_player_reports_player_final():
    m = _manager()
    m.user = _player(-1.0)
    m.aircraft[1] = _ai(1, "BEHIND", -2.0)
    departure = _ai(2, "DEP1", -300 / NM, state="HOLD_SHORT", on_ground=True, cross_nm=75 / NM)

    reason = m._why_waiting(departure, RWY)

    assert "Uniform Sierra Echo Romeo" in reason
    assert "Bravo Echo Hotel India November Delta" not in reason


def test_move_ground_traffic_uses_player_reason(monkeypatch):
    monkeypatch.setattr(manager, "cfg", types.SimpleNamespace(
        flightgear=types.SimpleNamespace(freq_tolerance=0.025),
    ))
    m = _manager()
    ctx = _ctx(-1.5)
    runway_state.set(ctx, RWY_OBJ)
    m.aircraft[1] = _ai(1, "ABC123", -2.0)

    m._move_ground_traffic(ctx)

    assert m.user is not None
    assert m.user.state == "ON_FINAL"
    assert runway_state.traffic_reason == ""

def test_stale_owner_behind_player_is_released():
    m = _manager()
    ctx = _ctx(-1.0)
    player = _player(-1.0)
    behind = _ai(1, "BEHIND", -2.0)
    m.user = player
    m.aircraft[1] = behind
    m._runway_owner = behind.slot_id

    assert m._try_lock_runway(behind, ctx, RWY) is False
    assert m._runway_owner is None
    assert m._user_runway_reason(RWY) == ""


def test_sync_user_uses_aircraft_perf_for_ground_separation():
    m = _manager()
    ctx = _ctx(-1.0, aircraft_type="B777")

    m._sync_user(ctx)

    assert m.user.perf is CLASSES["heavy"]
    assert m.ground.user_size == CLASSES["heavy"].size


def test_move_ground_traffic_blocks_runway_for_player_final():
    m = _manager()
    ctx = _ctx(-1.0)
    runway_state.set(ctx, RWY_OBJ)

    m._move_ground_traffic(ctx)

    assert m.ground.blocked_points
    assert all(0.0 <= along <= RWY.length for along, _ in (RWY.along_cross(p) for p in m.ground.blocked_points))


def test_move_ground_traffic_does_not_block_runway_when_holding_short():
    m = _manager()
    ctx = _ctx(-300 / NM, on_ground=True)
    runway_state.set(ctx, RWY_OBJ)

    m._move_ground_traffic(ctx)

    assert m.ground.blocked_points == []


def test_ai_lineup_ahead_on_runway_blocks_player_hold_short():
    m = _manager()
    ctx = _ctx(-300 / NM, on_ground=True)
    player = UserActor(frame=FRAME)
    player.sync(ctx, FRAME, RWY, "00")
    m.user = player
    lined_up = _ai(1, "DEP1", 60 / NM, state="LINEUP", on_ground=True)
    m.aircraft[1] = lined_up

    assert m._try_lock_runway(lined_up, ctx, RWY) is True
    m._queue_user(ctx, player.frame, RWY, RWY_OBJ)

    assert "traffic on runway" in runway_state.departure_block


def test_ai_lineup_behind_player_final_does_not_lock():
    m = _manager()
    ctx = _ctx(-1.0)
    player = _player(-1.0)
    behind = _ai(1, "DEP1", -2.0, state="LINEUP", on_ground=True)
    m.user = player
    m.aircraft[1] = behind

    assert m._try_lock_runway(behind, ctx, RWY) is False
    assert m._runway_owner is None
    assert m._user_runway_reason(RWY) == ""


def test_player_blocks_takeoff_when_departure_not_on_runway():
    m = _manager()
    m.user = _player(-1.0)
    departure = _ai(1, "DEP1", -300 / NM, state="HOLD_SHORT", on_ground=True, cross_nm=75 / NM)

    assert m._player_blocks_takeoff(departure, RWY) is True


def test_player_behind_runway_aircraft_does_not_block_takeoff():
    m = _manager()
    m.user = _player(-1.0)
    lined_up = _ai(1, "DEP1", 60 / NM, state="LINEUP", on_ground=True)

    assert m._player_blocks_takeoff(lined_up, RWY) is False


def test_player_ahead_on_runway_blocks_takeoff():
    m = _manager()
    m.user = _player(200 / NM, on_ground=True)
    lined_up = _ai(1, "DEP1", 100 / NM, state="LINEUP", on_ground=True)

    assert m._player_blocks_takeoff(lined_up, RWY) is True


def test_try_lock_runway_without_user_actor_uses_actor_conflicts():
    m = _manager()
    m.user = None
    ahead = _ai(1, "AHEAD", -1.0)
    behind = _ai(2, "BEHIND", -2.0)
    m.aircraft[1] = ahead
    m.aircraft[2] = behind

    assert m._try_lock_runway(behind, _ctx(-2.0), RWY) is False
    assert m._try_lock_runway(ahead, _ctx(-1.0), RWY) is True


def test_player_on_runway_blocks_departure_not_on_runway():
    m = _manager()
    m.user = _player(200 / NM, on_ground=True)
    departure = _ai(1, "DEP1", -300 / NM, state="HOLD_SHORT", on_ground=True, cross_nm=75 / NM)

    assert m._player_blocks_takeoff(departure, RWY) is True


def test_takeoff_start_clear_false_when_player_blocks():
    m = _manager()
    m.user = _player(200 / NM, on_ground=True)
    departure = _ai(1, "DEP1", 100 / NM, state="LINEUP", on_ground=True)
    m.aircraft[1] = departure

    assert m._takeoff_start_clear(departure, _ctx(200 / NM, on_ground=True), RWY) is False


def test_takeoff_start_clear_true_for_owner_with_clear_runway():
    m = _manager()
    m.user = _player(-2.0)
    departure = _ai(1, "DEP1", 60 / NM, state="LINEUP", on_ground=True)
    m.aircraft[1] = departure
    m._runway_owner = departure.slot_id

    assert m._takeoff_start_clear(departure, _ctx(-2.0), RWY) is True
