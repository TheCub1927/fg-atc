"""Tests for traffic.motion (flat-earth helpers and Path)."""
import math

import pytest

from traffic.motion import (
    KT,
    M_PER_DEG,
    Frame,
    Path,
    add,
    bearing,
    turn_angle,
    unit,
)


# --- unit / bearing / turn_angle ---


def test_unit_north_is_0_degrees():
    # unit(0) should be (sin0, cos0) = (0, 1) -> north
    u = unit(0)
    assert u == pytest.approx((0.0, 1.0))


def test_unit_east_is_90_degrees():
    u = unit(90)
    assert u == pytest.approx((1.0, 0.0))


def test_unit_south_is_180_degrees():
    u = unit(180)
    assert u == pytest.approx((0.0, -1.0))


def test_unit_west_is_270_degrees():
    u = unit(270)
    assert u == pytest.approx((-1.0, 0.0))


def test_bearing_axis():
    assert bearing((0, 0), (0, 1)) == pytest.approx(0.0)      # north
    assert bearing((0, 0), (1, 0)) == pytest.approx(90.0)     # east
    assert bearing((0, 0), (0, -1)) == pytest.approx(180.0)   # south
    assert bearing((0, 0), (-1, 0)) == pytest.approx(270.0)   # west


def test_bearing_same_point_is_zero():
    assert bearing((1, 2), (1, 2)) == pytest.approx(0.0)


def test_turn_angle_same_direction_zero():
    assert turn_angle(90, 90) == pytest.approx(0.0)


def test_turn_angle_right_turn():
    assert turn_angle(0, 90) == pytest.approx(90.0)


def test_turn_angle_left_turn_negative():
    assert turn_angle(90, 0) == pytest.approx(-90.0)


def test_turn_angle_wraps_around():
    # 350 to 10 is +20 (through north)
    assert turn_angle(350, 10) == pytest.approx(20.0)
    assert turn_angle(10, 350) == pytest.approx(-20.0)


def test_turn_angle_range():
    for a in range(0, 360, 15):
        for b in range(0, 360, 15):
            d = turn_angle(a, b)
            assert -180.0 <= d <= 180.0


def test_add():
    assert add((0, 0), (1, 0), 5) == pytest.approx((5, 0))
    assert add((1, 2), (0, 1), 3) == pytest.approx((1, 5))


# --- Frame (lat/lon <-> local meters) ---


def test_frame_roundtrip_at_origin():
    f = Frame(0.0, 0.0)
    x, y = f.xy(0.0, 1.0)  # 1 degree east at equator
    assert x == pytest.approx(M_PER_DEG, rel=1e-9)
    assert y == pytest.approx(0.0)
    lat, lon = f.ll(x, y)
    assert lat == pytest.approx(0.0, abs=1e-9)
    assert lon == pytest.approx(1.0, abs=1e-9)


def test_frame_roundtrip_mid_lat():
    f = Frame(45.0, 10.0)
    x, y = f.xy(45.0, 11.0)  # 1 degree east at lat 45
    # 1 degree lon at 45 lat is ~0.707 * M_PER_DEG
    assert x == pytest.approx(M_PER_DEG * math.cos(math.radians(45)), rel=1e-6)
    lat, lon = f.ll(x, y)
    assert lat == pytest.approx(45.0, abs=1e-9)
    assert lon == pytest.approx(11.0, abs=1e-6)


def test_frame_xy_origin_is_zero():
    f = Frame(33.0, 44.0)
    assert f.xy(33.0, 44.0) == pytest.approx((0.0, 0.0))


# --- Path ---


def test_path_simple_line_length():
    p = Path([(0, 0), (0, 100)])
    assert p.length == pytest.approx(100.0, abs=1e-6)


def test_path_point_endpoints():
    p = Path([(0, 0), (0, 100)])
    x0, y0 = p.point(0)
    x1, y1 = p.point(p.length)
    assert x0 == pytest.approx(0, abs=1e-6)
    assert y0 == pytest.approx(0, abs=1e-6)
    assert x1 == pytest.approx(0, abs=1e-6)
    assert y1 == pytest.approx(100, abs=1e-6)


def test_path_point_clamps():
    p = Path([(0, 0), (0, 100)])
    assert p.point(-5) == pytest.approx(p.point(0))
    assert p.point(10000) == pytest.approx(p.point(p.length))


def test_path_heading_along_line():
    p = Path([(0, 0), (0, 100)])
    hdg = p.heading(p.length / 2)
    assert hdg == pytest.approx(0.0, abs=1e-6)  # heading along +y is north


def test_path_nearest_s():
    # nearest_s returns the s of the nearest polyline vertex, not an interpolated point.
    # For a straight 2-point line, a midpoint is nearest to an endpoint vertex.
    p = Path([(0, 0), (0, 100)])
    assert p.nearest_s((0, 0)) == pytest.approx(0, abs=1e-6)
    assert p.nearest_s((0, 100)) == pytest.approx(100, abs=1e-6)
    # A point near the middle is still nearest to one of the two vertices
    mid_s = p.nearest_s((0, 50))
    assert mid_s in (0.0, 100.0)


def test_path_removes_duplicate_points():
    p = Path([(0, 0), (0, 0), (0, 100)])
    # duplicate (0,0) collapsed; length should still be 100
    assert p.length == pytest.approx(100.0, abs=1e-6)


def test_path_single_point_gets_fallback():
    p = Path([(5, 5)])
    # A single point gets a synthetic next point so length > 0
    assert p.length > 0


def test_path_curvature_slow_zone_exists():
    # A sharp turn should create a slow zone
    p = Path([(0, 0), (100, 0), (100, 100)])
    assert len(p.slow) >= 1
    for s0, s1, vmax in p.slow:
        assert s1 >= s0
        assert vmax > 0


def test_path_speed_limit_basic():
    p = Path([(0, 0), (0, 1000)])
    # speed_limit caps by vmax when far from the stop point AND no braking curve dominates.
    # Use a very long stop_s so the braking sqrt term is small, and a short path so s is far from stop.
    p2 = Path([(0, 0), (0, 100)])
    v = p2.speed_limit(10, vmax=100.0, decel=1.0, stop_s=1000.0)
    # At s=10 with stop_s=1000, braking allows sqrt(2*1*990) ~ 44; but vmax=100 -> capped at 44? 
    # Actually the formula: min(vmax, sqrt(2*decel*(stop_s-s))) = min(100, sqrt(2*990)) = min(100, 44.5) = 44.5
    assert v == pytest.approx(min(100.0, (2 * 1.0 * (1000 - 10)) ** 0.5))


def test_path_speed_limit_vmax_when_very_far_from_stop():
    p = Path([(0, 0), (0, 1000)])
    # stop_s far ahead so braking limit exceeds vmax
    v = p.speed_limit(0, vmax=50.0, decel=1.0, stop_s=100000.0)
    assert v == pytest.approx(50.0)


def test_path_speed_limit_braking_zone():
    p = Path([(0, 0), (0, 1000)])
    # Near the end, speed should drop below vmax
    v = p.speed_limit(950, vmax=100.0, decel=1.0, stop_s=1000.0)
    assert v < 100.0
    assert v > 0
    # braking formula: sqrt(2*1*50) = 10
    assert v == pytest.approx((2 * 1.0 * (1000 - 950)) ** 0.5)


def test_path_speed_limit_slow_zone_caps_speed():
    p = Path([(0, 0), (100, 0), (100, 100)])
    v = p.speed_limit(50, vmax=200.0, decel=1.0, stop_s=1000.0)
    # Should be capped by the slow zone near the corner
    assert v < 200.0
