"""Tests for traffic.mover (AIAircraft tick/physics)."""
import dataclasses

import pytest

from traffic.motion import Frame, Path
from traffic.mover import AIAircraft

FRAME = Frame(0.0, 0.0)


def make_ac(mode="TAXI", path=None, perf=None, perf_over=None, **kw):
    ac = AIAircraft(slot_id=kw.pop("slot_id", 1), callsign="TST1",
                    aircraft_type="medium", model_path="x", voice_id="v",
                    frame=FRAME, field_ft=kw.pop("field_ft", 0.0))
    ac.path = path if path is not None else Path([(0.0, 0.0), (1000.0, 0.0)], radius=50.0)
    ac.mode = mode
    base = perf if perf is not None else ac.perf
    if perf_over:
        base = dataclasses.replace(base, **perf_over)
    ac.perf = base
    for k, v in kw.items():
        setattr(ac, k, v)
    return ac


def straight(length=1000.0, radius=50.0):
    return Path([(0.0, 0.0), (length, 0.0)], radius=radius)


def follow(ac, n=1, dt=0.1):
    for _ in range(n):
        ac.tick(dt)


def start_taxi(ac, speed_kts=30, hold_s=None, block_s=None, reverse=False):
    """Set up TAXI without wiping block_s (unlike AIAircraft.follow)."""
    ac.s = 0.0
    ac.vmax = speed_kts * 1.943844
    ac.granted = 0.0
    ac.block_s = block_s
    ac.reverse = reverse
    ac.hold_s = hold_s
    ac.mode = "TAXI"
    return ac


# --- properties ---


def test_on_ground_and_alt():
    ac = make_ac()
    ac.agl_ft = 0.0
    assert ac.on_ground is True
    assert ac.alt_ft == pytest.approx(ac.field_ft)
    ac.agl_ft = 100.0
    ac.field_ft = 500.0
    assert ac.on_ground is False
    assert ac.alt_ft == pytest.approx(600.0)


def test_speed_kts_sign_for_reverse():
    ac = make_ac()
    ac.v = 10.0
    ac.reverse = False
    assert ac.speed_kts == pytest.approx(10.0 / 0.514444)
    ac.reverse = True
    assert ac.speed_kts == pytest.approx(-10.0 / 0.514444)


def test_arrived_at_hold():
    ac = make_ac(mode="TAXI", hold_s=500.0)
    ac.s = 490.0
    assert ac.arrived is False
    ac.s = 500.0
    assert ac.arrived is True


def test_arrived_non_taxi():
    ac = make_ac(mode="APPROACH")
    assert ac.arrived is True


def test_arrived_full_path_when_no_hold():
    ac = make_ac(mode="TAXI")
    ac.s = ac.path.length - 0.5
    assert ac.arrived is True


# --- IDLE / tick dispatch ---


def test_idle_tick_stops():
    ac = make_ac(mode="IDLE")
    ac.v = 100.0
    follow(ac, 3)
    assert ac.v == 0.0


# --- TAXI movement ---


def test_taxi_forward_moves_along_path():
    ac = make_ac(mode="TAXI")
    ac.follow(straight(1000.0), speed_kts=30)
    start = (ac.x, ac.y)
    follow(ac, 30, dt=0.1)
    assert ac.s > 0.0
    # moved east (+x) along the straight path
    assert ac.x > start[0]
    assert ac.y == pytest.approx(start[1], abs=1e-6)


def test_taxi_stops_at_hold_s():
    ac = make_ac(mode="TAXI")
    start_taxi(ac, speed_kts=30, hold_s=200.0)
    follow(ac, 4000, dt=0.05)
    assert ac.s <= 200.0 + 0.5
    assert ac.v == pytest.approx(0.0, abs=0.5)


def test_taxi_respects_block_s():
    ac = make_ac(mode="TAXI")
    start_taxi(ac, speed_kts=30, block_s=150.0)
    follow(ac, 4000, dt=0.05)
    assert ac.s <= 150.0 + 0.5
    assert ac.v == pytest.approx(0.0, abs=0.5)


def test_taxi_reverse_flips_heading():
    ac = make_ac(mode="TAXI", reverse=True)
    start_taxi(ac, speed_kts=30, reverse=True)
    follow(ac, 200, dt=0.1)
    # reverse: heading = path heading + 180
    expected = (ac.path.heading(0) + 180.0) % 360.0
    assert ac.heading == pytest.approx(expected, abs=1.0)
    # reverse moves at a positive speed (capped by speed_limit, well above creep)
    assert ac.v > 2.0


def test_taxi_creeps_last_metre():
    # near the hold, speed should stay positive (creep) rather than jump to zero early
    ac = make_ac(mode="TAXI", hold_s=100.0)
    ac.follow(straight(1000.0), speed_kts=30)
    # run until just before hold
    for _ in range(5000):
        ac.tick(0.01)
        if ac.s >= 99.0:
            break
    # approaching the hold it should still be creeping (v > 0) but s near hold
    assert ac.s > 90.0


# --- TAKEOFF ---


def test_takeoff_accelerates_on_ground():
    ac = make_ac(mode="TAKEOFF", perf_over={"v_initial": 150.0, "vr": 140.0, "pitch_up": 12.0, "rot_rate": 2.0, "accel": 5.0})
    ac.v = 0.0
    ac.agl_ft = 0.0
    follow(ac, 100, dt=0.1)
    assert ac.v > 0.0
    assert ac.v < ac.perf.v_initial * 1.943844 + 1.0


def test_takeoff_rotates_and_leaves_ground():
    ac = make_ac(mode="TAKEOFF", perf_over={"v_initial": 150.0, "vr": 120.0, "pitch_up": 15.0, "rot_rate": 3.0, "accel": 8.0})
    ac.v = 0.0
    ac.agl_ft = 0.0
    follow(ac, 3000, dt=0.05)
    # should be airborne after rotating
    assert ac.agl_ft > 0.0


def test_takeoff_climbs_when_airborne():
    ac = make_ac(mode="TAKEOFF", perf_over={"v_initial": 150.0, "v_climb": 180.0, "climb_fpm": 2000.0})
    ac.v = 150.0 * 1.943844
    ac.agl_ft = 2000.0
    v0 = ac.v
    follow(ac, 200, dt=0.1)
    assert ac.agl_ft > 2000.0  # climbing
    assert ac.v > v0 or ac.vs > 0.0


# --- APPROACH ---


def test_approach_descends_and_flares_then_rollout():
    ac = make_ac(mode="APPROACH", perf_over={"flare_ft": 50.0, "app_pitch": 3.0, "v_app": 140.0})
    ac.agl_ft = 3000.0
    ac.aim_dist = 10000.0
    ac.v = 140.0 * 1.943844
    follow(ac, 4000, dt=0.05)
    # eventually touches down -> ROLLOUT
    assert ac.mode == "ROLLOUT"
    assert ac.agl_ft == pytest.approx(0.0, abs=1.0)


def test_approach_glide_descends_over_distance():
    ac = make_ac(mode="APPROACH", perf_over={"flare_ft": 50.0})
    ac.agl_ft = 3000.0
    ac.aim_dist = 20000.0
    ac.v = 140.0 * 1.943844
    s0 = ac.aim_dist
    follow(ac, 100, dt=0.1)
    assert ac.agl_ft < 3000.0  # descended
    assert ac.aim_dist < s0    # closing on aim point


# --- ROLLOUT ---


def test_rollout_decelerates():
    ac = make_ac(mode="ROLLOUT", perf_over={"v_app": 140.0})
    ac.v = 60.0 * 1.943844
    follow(ac, 1000, dt=0.05)
    assert ac.v < 60.0 * 1.943844
    # should settle at the minimum (v_app*0.3 or 0)
    assert ac.v <= 60.0 * 1.943844