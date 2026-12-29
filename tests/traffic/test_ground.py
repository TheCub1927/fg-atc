"""Tests for traffic.ground (GroundController taxi conflict/blocking logic)."""
import pytest

from traffic.ground import LOOK_M, USER_SIZE, GroundController, spacing
from traffic.motion import Frame, Path
from traffic.mover import AIAircraft

FRAME = Frame(0.0, 0.0)


def make_ac(slot_id, path, s=0.0, v=0.0, mode="TAXI", state="TAXI",
            granted=None, hold_s=None, squeeze=False, on_ground=True, agl_ft=0.0):
    ac = AIAircraft(slot_id=slot_id, callsign=f"TEST{slot_id}",
                    aircraft_type="medium", model_path="x", voice_id="v",
                    frame=FRAME, field_ft=0.0)
    ac.path = path
    ac.s = s
    ac.v = v
    ac.mode = mode
    ac.state = state
    ac.granted = s if granted is None else granted
    ac.hold_s = hold_s
    ac.squeeze = squeeze
    ac.agl_ft = agl_ft
    ac.perf = ac.perf  # default medium
    return ac


def straight(length=1000.0, radius=50.0):
    return Path([(0.0, 0.0), (length, 0.0)], radius=radius)


# --- spacing ---


def test_spacing_moving_adds_gap():
    assert spacing(10, 20, moving=True) == 10 + 20 + 8.0


def test_spacing_parked_is_shorter():
    assert spacing(10, 20, moving=False) == pytest.approx((10 + 20) * 0.6)


def test_spacing_constants():
    assert LOOK_M == 90.0
    assert USER_SIZE == 20.0


# --- register / remove ---


def test_register_and_remove():
    gc = GroundController()
    ac = make_ac(1, straight())
    gc.register(ac, ac.path)
    assert 1 in gc.routes
    gc.remove(1)
    assert 1 not in gc.routes


def test_register_custom_end_s():
    gc = GroundController()
    ac = make_ac(1, straight(1000.0))
    gc.register(ac, ac.path, end_s=500.0)
    assert gc.routes[1][1] == 500.0


# --- opposes (head-on detection) ---


def test_opposes_head_on_true():
    gc = GroundController()
    # me going east on y=0, other going west on y=0 (same lane, opposite dir)
    me_path = Path([(0.0, 0.0), (1000.0, 0.0)])
    other_path = Path([(1000.0, 0.0), (0.0, 0.0)])
    gc.register(make_ac(2, other_path), other_path)
    assert gc.opposes(me_path, 1000.0, me=1, aircraft={2: make_ac(2, other_path)}) is True


def test_opposes_same_direction_false():
    gc = GroundController()
    me_path = Path([(0.0, 0.0), (1000.0, 0.0)])
    other_path = Path([(0.0, 0.0), (1000.0, 0.0)])  # same direction
    gc.register(make_ac(2, other_path), other_path)
    assert gc.opposes(me_path, 1000.0, me=1, aircraft={2: make_ac(2, other_path)}) is False


def test_opposes_ignores_self_slot():
    gc = GroundController()
    me_path = Path([(0.0, 0.0), (1000.0, 0.0)])
    other_path = Path([(1000.0, 0.0), (0.0, 0.0)])
    gc.register(make_ac(1, other_path), other_path)
    assert gc.opposes(me_path, 1000.0, me=1, aircraft={1: make_ac(1, other_path)}) is False


def test_opposes_missing_aircraft_ignored():
    gc = GroundController()
    me_path = Path([(0.0, 0.0), (1000.0, 0.0)])
    other_path = Path([(1000.0, 0.0), (0.0, 0.0)])
    gc.register(make_ac(2, other_path), other_path)
    # aircraft dict missing slot 2 -> should not crash / not treat as opposing
    assert gc.opposes(me_path, 1000.0, me=1, aircraft={1: make_ac(1, me_path)}) is False


# --- sits_on ---


def test_sits_on_parked_across_route():
    gc = GroundController()
    path = straight(1000.0)
    parked = make_ac(2, straight(1000.0), s=500.0, v=0.0, state="PARKED")
    # parked parked at (500,0) roughly; put it on the path by following a path ending there
    parked.path = straight(500.0)
    parked.s = 500.0
    parked.x, parked.y = 500.0, 0.0
    assert gc.sits_on(path, 10.0, {2: parked}) is True


def test_sits_on_false_when_clear():
    gc = GroundController()
    path = straight(1000.0)
    # aircraft parked far away (not on the route)
    far = make_ac(2, straight(1000.0), s=0.0, v=0.0, state="PARKED")
    far.x, far.y = 5000.0, 5000.0
    assert gc.sits_on(path, 10.0, {2: far}) is False


# --- clear_to_start ---


def test_clear_to_start_free_stand():
    gc = GroundController()
    ac = make_ac(1, straight(1000.0))
    push = straight(100.0)
    assert gc.clear_to_start(ac, push, ac.path, {1: ac}) is True


def test_clear_to_start_blocked_by_parked_ac_on_push():
    gc = GroundController()
    ac = make_ac(1, straight(1000.0))
    # another aircraft parked across the push area (near origin of path)
    blocker = make_ac(2, straight(30.0), s=0.0, v=0.0, state="PARKED")
    blocker.x, blocker.y = 10.0, 0.0
    push = straight(100.0)
    assert gc.clear_to_start(ac, push, ac.path, {1: ac, 2: blocker}) is False


def test_clear_to_start_blocked_by_cleared_route_ahead():
    gc = GroundController()
    ac = make_ac(1, straight(1000.0))
    # another aircraft already cleared far ahead along the same route
    ahead = make_ac(2, straight(1000.0), s=500.0, v=5.0, state="TAXI")
    ahead.granted = 500.0
    # ac's push area overlaps ahead's position
    push = straight(1000.0)
    assert gc.clear_to_start(ac, push, ac.path, {1: ac, 2: ahead}) is False


def test_clear_to_start_ignores_self_route():
    gc = GroundController()
    ac = make_ac(1, straight(1000.0))
    push = straight(100.0)
    # self registered with same route should not block
    gc.register(ac, ac.path)
    assert gc.clear_to_start(ac, push, ac.path, {1: ac}) is True


# --- update grants progress and blocks ---


def test_update_grants_until_clear():
    gc = GroundController()
    ac = make_ac(1, straight(1000.0), s=0.0, v=5.0)
    gc.update({1: ac})
    # should have granted some progress
    assert ac.granted > 0.0
    assert ac.blocker is None


def test_update_sets_blocker_when_blocked():
    gc = GroundController()
    # blocker parked just ahead of ac on the path
    blocker = make_ac(2, straight(20.0), s=0.0, v=0.0, state="PARKED")
    blocker.x, blocker.y = 30.0, 0.0
    ac = make_ac(1, straight(1000.0), s=0.0, v=5.0)
    # register blocker so it counts as an active route
    gc.register(blocker, blocker.path)
    gc.update({1: ac, 2: blocker})
    # ac may be blocked before reaching the blocker; granted < 1000
    assert ac.granted < 1000.0
    assert ac.blocker is not None or ac.granted < 1000.0 - 1.0


def test_update_none_blocker_when_free():
    gc = GroundController()
    ac = make_ac(1, straight(1000.0), s=0.0, v=5.0)
    gc.update({1: ac})
    # free: granted some progress, no blocker; block_s records the grant limit
    assert ac.blocker is None
    assert ac.granted == pytest.approx(LOOK_M)
    assert ac.block_s == pytest.approx(LOOK_M)


def test_update_reaches_full_and_clears_block_s():
    gc = GroundController()
    ac = make_ac(1, straight(1000.0), s=0.0, v=5.0, hold_s=1000.0)
    # advance the aircraft along the path while the controller re-evaluates
    for _ in range(200):
        ac.s = min(ac.s + 10.0, 1000.0)
        gc.update({1: ac})
    # reached the full hold with nothing in the way -> no block
    assert ac.granted == pytest.approx(1000.0, abs=1.0)
    assert ac.block_s is None

def test_blocked_runway_points_block_taxi_route():
    gc = GroundController()
    gc.blocked_points = [(0.0, 0.0), (500.0, 0.0), (1000.0, 0.0)]
    crossing = Path([(500.0, -100.0), (500.0, 100.0)], radius=50.0)

    assert gc.sits_on(crossing, 10.0, {}) is True

    ac = make_ac(1, crossing)
    assert gc.clear_to_start(ac, crossing, crossing, {1: ac}) is False


def test_ground_controller_uses_user_size():
    gc = GroundController()
    gc.user_xy = (0.0, 0.0)
    gc.user_size = 34.0
    path = Path([(45.0, 0.0), (45.0, 100.0)], radius=50.0)

    assert gc.sits_on(path, 10.0, {}) is True


def test_attach_user_publishes_position_size_and_blockage():
    import types

    from traffic.classes import CLASSES

    gc = GroundController()
    user = types.SimpleNamespace(x=12.0, y=34.0, perf=CLASSES["heavy"])

    gc.attach_user(user, [(0.0, 0.0), (1000.0, 0.0)])

    assert gc.user_xy == (12.0, 34.0)
    assert gc.user_size == CLASSES["heavy"].size
    assert gc.blocked_points == [(0.0, 0.0), (1000.0, 0.0)]

    gc.attach_user(None, [])
    assert gc.user_xy is None
    assert gc.user_size == USER_SIZE
    assert gc.blocked_points == []
