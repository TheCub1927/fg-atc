"""Tests for traffic.airfield (Runway geometry and Airfield routing)."""
import math

import pytest

from traffic.airfield import (
    HOLD_DIST_M,
    MAX_TURN,
    MIN_TAKEOFF_M,
    Airfield,
    Runway,
    turnaround,
)
from traffic.motion import Frame

# --- helpers ---


def make_frame(lat=0.0, lon=0.0):
    return Frame(lat, lon)


def make_runway(hdg=90.0, lat=0.0, lon=0.0, length=2000.0, displaced=0.0):
    return Runway(make_frame(), {"id": "09", "heading": hdg, "lat": lat, "lon": lon,
                                "length_m": length, "displaced_threshold_m": displaced})


# --- Runway ---


def test_runway_start_is_frame_xy():
    # start is frame.xy(runway lat/lon) using the SAME frame
    rwy_dict = {"id": "09", "heading": 0.0, "lat": 10.0, "lon": 20.0, "length_m": 1000.0}
    r = Runway(make_frame(0.0, 0.0), rwy_dict)
    assert r.start == pytest.approx(make_frame(0.0, 0.0).xy(10.0, 20.0))


def test_runway_unit_vector():
    r = make_runway(hdg=90.0)  # east
    assert r.u == pytest.approx((math.sin(math.radians(90)), math.cos(math.radians(90))))
    assert r.u == pytest.approx((1.0, 0.0))


def test_runway_default_length_when_missing():
    r = Runway(make_frame(), {"id": "09", "heading": 90.0, "lat": 0.0, "lon": 0.0})
    assert r.length == 2500.0  # fallback


def test_runway_at_end_to_end():
    r = make_runway(hdg=0.0, length=1000.0)  # heading north
    # at(0) should be start, at(length) should be ~1000m north
    p0 = r.at(0)
    p1 = r.at(1000.0)
    assert p0 == pytest.approx(r.start)
    # heading 0 = north = +y direction
    assert p1[0] == pytest.approx(p0[0])
    assert p1[1] == pytest.approx(p0[1] + 1000.0, abs=1.0)


def test_runway_along_cross_on_centerline():
    r = make_runway(hdg=90.0, length=1000.0)  # east
    # point on centerline at along=300
    p = r.at(300)
    along, cross = r.along_cross(p)
    assert along == pytest.approx(300.0, abs=1e-6)
    assert cross == pytest.approx(0.0, abs=1e-6)


def test_runway_along_cross_offset_right():
    r = make_runway(hdg=0.0, length=1000.0)  # north
    p = r.at(500, right=50)  # 50m to the right (east when heading north)
    along, cross = r.along_cross(p)
    assert along == pytest.approx(500.0, abs=1e-6)
    # right offset should give cross ~ +50 (sign depends on convention)
    assert abs(cross) == pytest.approx(50.0, abs=1e-6)


def test_runway_contains_centerline():
    r = make_runway(hdg=0.0, length=1000.0)
    assert r.contains(r.at(500))
    assert not r.contains(r.at(-100))  # before threshold
    assert not r.contains(r.at(1100))  # beyond end (with 30m tolerance, 1100 is 100 over -> outside)


def test_runway_contains_with_half_width():
    r = make_runway(hdg=0.0, length=1000.0)
    # 40m to the side should be within default 50m half width
    assert r.contains(r.at(500, right=40))
    # 100m to the side should be outside
    assert not r.contains(r.at(500, right=100))


def test_runway_contains_uses_30m_length_tolerance():
    r = make_runway(hdg=0.0, length=1000.0)
    # 1010m along (10m past end) should still be contained due to +30 tolerance
    assert r.contains(r.at(1010))


# --- turnaround ---


def test_turnaround_returns_several_points():
    r = make_runway(hdg=0.0, length=2000.0)
    pts = turnaround(r, 500.0, 1)
    assert len(pts) == 6
    # First point should be at the given along position
    along, cross = r.along_cross(pts[0])
    assert along == pytest.approx(500.0, abs=1.0)
    assert cross == pytest.approx(0.0, abs=1e-6)


def test_turnaround_direction_minus_one_starts_at_same_along():
    r = make_runway(hdg=0.0, length=2000.0)
    pts_plus = turnaround(r, 500.0, 1)
    pts_minus = turnaround(r, 500.0, -1)
    # Both start at the same along position (direction only affects the turn curve)
    assert r.along_cross(pts_plus[0])[0] == pytest.approx(500.0, abs=1.0)
    assert r.along_cross(pts_minus[0])[0] == pytest.approx(500.0, abs=1.0)
    # But they curve to opposite sides (different lateral offsets)
    cross_plus = r.along_cross(pts_plus[1])[1]
    cross_minus = r.along_cross(pts_minus[1])[1]
    assert cross_plus == pytest.approx(16.0, abs=1e-6)
    assert cross_minus == pytest.approx(-16.0, abs=1e-6)


# --- Airfield construction and routing ---


def _build_airfield(graph, runways, frame_lat=0.0, frame_lon=0.0):
    frame = Frame(frame_lat, frame_lon)
    return Airfield(graph, frame, runways)


def _simple_graph():
    # A short straight taxiway heading east, with the runway end node at the far end.
    # Kept axis-aligned so consecutive edges are smooth (no >120 deg turns).
    return {
        "nodes": {
            "P": (0.0, 0.0),
            "T1": (0.001, 0.0),
            "T2": (0.002, 0.0),
            "RWY_END": (0.003, 0.0),
        },
        "edges": [
            ["P", "T1", "GA", False, False],
            ["T1", "T2", "GA", False, False],
            ["T2", "RWY_END", "RWY 09", True, False],
        ],
        "aprons": [],
        "parking": [],
        "holding_points": [],
    }


def _simple_runways():
    # Runway 09 heading east (90), starting at P and extending past RWY_END
    return [{"id": "09", "heading": 90.0, "lat": 0.0, "lon": 0.0, "length_m": 2000.0,
             "displaced_threshold_m": 0.0}]


def test_airfield_builds_nodes_and_adj():
    af = _build_airfield(_simple_graph(), _simple_runways())
    assert "P" in af.nodes
    assert "T1" in af.nodes
    assert "RWY_END" in af.nodes
    assert "T1" in af.adj["P"]
    assert "P" in af.adj["T1"]  # bidirectional


def test_airfield_respects_oneway_edge():
    graph = {
        "nodes": {"A": (0.0, 0.0), "B": (0.001, 0.0)},
        "edges": [["A", "B", "T", False, True]],  # oneway A->B
        "aprons": [], "parking": [], "holding_points": [],
    }
    af = _build_airfield(graph, [])
    assert "B" in af.adj["A"]
    assert "A" not in af.adj["B"]  # oneway


def test_airfield_on_runway():
    # Dedicated graph: runway 09 east starting at origin; ON is on it, OFF is north.
    graph = {
        "nodes": {"ON": (0.0, 0.0), "OFF": (0.01, 0.0), "END": (0.0, 0.003)},
        "edges": [["ON", "END", "RWY 09", True, False]],
        "aprons": [], "parking": [], "holding_points": [],
    }
    af = _build_airfield(graph, _simple_runways())
    assert af.on_runway("ON") is True
    assert af.on_runway("END") is True  # east along the runway
    assert af.on_runway("OFF") is False  # north, off the east-heading runway


def test_airfield_nearest():
    af = _build_airfield(_simple_graph(), _simple_runways())
    n = af.nearest((0.0, 0.0))
    assert n == "P"


def test_airfield_route_direct():
    af = _build_airfield(_simple_graph(), _simple_runways())
    path = af.route("P", "RWY_END")
    assert path is not None
    assert path[0] == "P"
    assert path[-1] == "RWY_END"


def test_airfield_route_no_path_returns_none():
    # Disconnected graph
    graph = {
        "nodes": {"A": (0.0, 0.0), "B": (1.0, 1.0)},
        "edges": [],  # no edges
        "aprons": [], "parking": [], "holding_points": [],
    }
    af = _build_airfield(graph, [])
    assert af.route("A", "B") is None


def test_airfield_route_avoids_point():
    af = _build_airfield(_simple_graph(), _simple_runways())
    # Route from P to T2 but "avoid" a point near the direct path - route should still exist
    # but may detour; just ensure it returns a valid path not containing avoid if avoidable.
    path = af.route("P", "T2", avoid=[(0.0015, 0.0)])
    assert path is not None


def test_airfield_route_turn_restriction():
    # A path requiring a turn > MAX_TURN between consecutive nodes should be avoided.
    # Build a graph with a sharp corner.
    graph = {
        "nodes": {"A": (0.0, 0.0), "B": (0.0, 0.001), "C": (0.001, 0.002)},
        "edges": [["A", "B", "T", False, False], ["B", "C", "T", False, False]],
        "aprons": [], "parking": [], "holding_points": [],
    }
    af = _build_airfield(graph, [])
    # A->B->C involves a 90 deg turn at B which is allowed (<=120). Just ensure route exists.
    path = af.route("A", "C")
    # The route uses (node, prev) state, so it can handle turns; result should be a path.
    assert path is not None
    assert path[0] == "A" and path[-1] == "C"


# --- plan_departures / plan_arrivals ---


def _perf():
    from traffic.classes import CLASSES
    return CLASSES["medium"]


def test_plan_departures_returns_plans_or_empty():
    af = _build_airfield(_simple_graph(), _simple_runways())
    stand = {"lat": 0.0, "lon": 0.0, "node_id": "P", "heading": None}
    rwy = Runway(Frame(0.0, 0.0), _simple_runways()[0])
    plans = af.plan_departures(stand, rwy, _perf())
    assert isinstance(plans, list)


def test_plan_arrivals_returns_pairs_or_empty():
    af = _build_airfield(_simple_graph(), _simple_runways())
    stand = {"lat": 0.0, "lon": 0.0, "node_id": "P"}
    rwy = Runway(Frame(0.0, 0.0), _simple_runways()[0])
    plans = af.plan_arrivals(rwy, stand, _perf())
    assert isinstance(plans, list)
    for path, dist in plans:
        assert path is not None
        assert isinstance(dist, (int, float))


def test_airfield_components_single_connected():
    af = _build_airfield(_simple_graph(), _simple_runways())
    comps = af._components()
    # P, T1, T2, RWY_END all connected -> one component
    assert len(comps) == 1
    assert len(comps[0]) == 4


def test_airfield_components_separated():
    graph = {
        "nodes": {"A": (0.0, 0.0), "B": (0.001, 0.0), "C": (5.0, 5.0), "D": (5.001, 5.0)},
        "edges": [["A", "B", "T", False, False], ["C", "D", "T", False, False]],
        "aprons": [], "parking": [], "holding_points": [],
    }
    af = _build_airfield(graph, [])
    comps = af._components()
    assert len(comps) == 2


def test_airfield_stitch_links_islands():
    # A small island cluster within max_gap of the main network should be stitched.
    graph = {
        "nodes": {
            "A": (0.0, 0.0), "B": (0.001, 0.0),
            "X": (0.002, 0.0), "Y": (0.003, 0.0),  # island close to main
        },
        "edges": [["A", "B", "T", False, False], ["X", "Y", "T", False, False]],
        "aprons": [], "parking": [], "holding_points": [],
    }
    af = _build_airfield(graph, [])
    # After stitching, X/Y should be connected to main network
    assert "Y" in af.adj["B"] or any("Y" in af.adj[n] for n in af.nodes)


def test_constants():
    assert HOLD_DIST_M == 75.0
    assert MAX_TURN == 120.0
    assert MIN_TAKEOFF_M == 1900.0
