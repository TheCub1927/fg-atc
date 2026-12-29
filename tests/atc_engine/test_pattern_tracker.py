"""Tests for atc_engine.pattern_tracker (circuit leg detection)."""
import pytest

from atc_engine.pattern_tracker import _angle_diff, detect_circuit_leg


# --- _angle_diff ---


def test_angle_diff_same():
    assert _angle_diff(90, 90) == pytest.approx(0.0)


def test_angle_diff_right_positive():
    assert _angle_diff(100, 90) == pytest.approx(10.0)


def test_angle_diff_left_negative():
    assert _angle_diff(80, 90) == pytest.approx(-10.0)


def test_angle_diff_wraps():
    # _angle_diff(a, b) = (a - b + 180) % 360 - 180
    # From 350 to 10 is +20 (through north), so _angle_diff(10, 350) = +20
    assert _angle_diff(10, 350) == pytest.approx(20.0)
    assert _angle_diff(350, 10) == pytest.approx(-20.0)


def test_angle_diff_range():
    for a in range(0, 360, 10):
        for b in range(0, 360, 10):
            d = _angle_diff(a, b)
            assert -180.0 <= d <= 180.0


# --- detect_circuit_leg ---


def _ctx(on_ground, lat, lon, heading, dist):
    ctx = type("Ctx", (), {})()
    ctx.sim = type("Sim", (), {})()
    ctx.sim.on_ground = on_ground
    ctx.sim.lat = lat
    ctx.sim.lon = lon
    ctx.sim.heading = heading
    ctx.dist_to_airport_nm = dist
    return ctx


RWY = {"id": "17", "heading": 170.0, "lat": 0.0, "lon": 0.0}


def test_detect_on_ground():
    ctx = _ctx(True, 0.0, 0.0, 170.0, 0.1)
    assert detect_circuit_leg(ctx, RWY, "left") == "GROUND"


def test_detect_no_runway_returns_airborne():
    ctx = _ctx(False, 0.0, 0.0, 170.0, 5.0)
    assert detect_circuit_leg(ctx, {}, "left") == "AIRBORNE"
    assert detect_circuit_leg(ctx, None, "left") == "AIRBORNE"


def test_detect_aligned_far_is_upwind_or_final():
    # Heading aligned with runway, far away -> UPWIND (or FINAL if bearing matches)
    ctx = _ctx(False, 0.05, 0.0, 170.0, 5.0)
    result = detect_circuit_leg(ctx, RWY, "left")
    assert result in ("UPWIND", "FINAL")


def test_detect_final_when_bearing_matches_heading():
    # Aircraft north of runway, heading south (~180), runway heading 170.
    # Bearing to runway ~180, within 35 of heading 170 and within 30 of 170 -> FINAL
    ctx = _ctx(False, 0.05, 0.0, 170.0, 5.0)
    # brg_to_rwy from lat 0.05 to lat 0.0 is ~180; ac_hdg 170; diff 10 <=35 -> FINAL
    assert detect_circuit_leg(ctx, RWY, "left") == "FINAL"


def test_detect_downwind_opposite_heading():
    # Heading ~opposite to runway (170 vs 350) -> DOWNWIND
    ctx = _ctx(False, 0.0, 0.05, 350.0, 1.0)
    assert detect_circuit_leg(ctx, RWY, "left") == "DOWNWIND"


def test_detect_crosswind_or_base_left_pattern():
    # Perpendicular heading. For left pattern, diff<0 -> CROSSWIND, diff>0 -> BASE.
    # heading 80 vs rwy 170: diff = -90 (left) -> CROSSWIND for left pattern
    ctx = _ctx(False, 0.0, 0.05, 80.0, 1.0)
    assert detect_circuit_leg(ctx, RWY, "left") == "CROSSWIND"
    # heading 260 vs 170: diff = +90 (right) -> BASE for left pattern
    ctx2 = _ctx(False, 0.0, 0.05, 260.0, 1.0)
    assert detect_circuit_leg(ctx2, RWY, "left") == "BASE"


def test_detect_crosswind_or_base_right_pattern():
    # For right pattern, the mapping flips: diff<0 -> BASE, diff>0 -> CROSSWIND
    ctx_left = _ctx(False, 0.0, 0.05, 80.0, 1.0)   # diff -90 -> BASE for right
    assert detect_circuit_leg(ctx_left, RWY, "right") == "BASE"
    ctx_right = _ctx(False, 0.0, 0.05, 260.0, 1.0)  # diff +90 -> CROSSWIND for right
    assert detect_circuit_leg(ctx_right, RWY, "right") == "CROSSWIND"


def test_detect_aligned_near_threshold_not_final():
    # Very close (<0.4 nm) but heading aligned; the FINAL check requires dist>0.4, so UPWIND
    ctx = _ctx(False, 0.001, 0.0, 170.0, 0.1)
    assert detect_circuit_leg(ctx, RWY, "left") == "UPWIND"
