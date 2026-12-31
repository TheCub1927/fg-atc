"""Tests for airports.taxi_router using the hand-mapped HUEN GeoJSON.

The GeoJSON lives at airports/airports/HUEN.geojson. We point CUSTOM_GEOJSON_DIR at
that parent directory so get_taxi_graph() resolves it without touching the network or
FlightGear groundnet.
"""
import os

import pytest

from airports import taxi_router

GEOJSON_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "airports", "airports")

# Coordinates pulled from HUEN.geojson
GATE_7 = (0.045329, 32.441947)
GATE_51 = (0.031343, 32.443551)
GATE_2_APRON2 = (0.044171, 32.454538)

RWY_17_THRESH = {"id": "17", "lat": 0.055554, "lon": 32.436211}
RWY_35_THRESH = {"id": "35", "lat": 0.022855, "lon": 32.440764}
RWY_30_THRESH = {"id": "30", "lat": 0.039930, "lon": 32.457103}

HAS_GEOJSON = os.path.isfile(os.path.join(GEOJSON_DIR, "HUEN.geojson"))


@pytest.fixture(autouse=True)
def point_geojson(monkeypatch):
    monkeypatch.setattr(taxi_router, "CUSTOM_GEOJSON_DIR", GEOJSON_DIR)


@pytest.fixture(scope="module")
def graph():
    return taxi_router.get_taxi_graph("HUEN", GATE_7[0], GATE_7[1])


# --- Helper / geometry unit tests (no GeoJSON needed) ---


def test_haversine_known_distance():
    # ~111.19 km per degree of latitude at the equator
    d = taxi_router._haversine_m(0.0, 0.0, 1.0, 0.0)
    assert 111000 < d < 111400


def test_haversine_symmetric():
    assert taxi_router._haversine_m(12.3, 45.6, -12.3, -45.6) == pytest.approx(
        taxi_router._haversine_m(-12.3, -45.6, 12.3, 45.6)
    )


def test_haversine_same_point_is_zero():
    assert taxi_router._haversine_m(10.0, 20.0, 10.0, 20.0) == 0.0


def test_node_id_format():
    # f"{lat:.6f},{lon:.6f}" with round-half-to-even on the trailing 5
    assert taxi_router._node_id(1.2345678, 8.9012345) == "1.234568,8.901234"


def test_project_point_to_segment_endpoints():
    # A segment along x (lon) at lat=0
    t, dist = taxi_router._project_point_to_segment(0.0, 0.0, 0.0, 0.0, 0.0, 1.0)
    assert t == pytest.approx(0.0)
    assert dist == pytest.approx(0.0)

    t, dist = taxi_router._project_point_to_segment(0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
    assert t == pytest.approx(1.0)
    assert dist == pytest.approx(0.0)


def test_project_point_to_segment_perpendicular():
    # Point off the middle of a segment
    t, dist = taxi_router._project_point_to_segment(1.0, 0.5, 0.0, 0.0, 0.0, 1.0)
    assert t == pytest.approx(0.5, abs=1e-3)
    assert dist > 0


def test_segment_intersection_basic():
    # Two perpendicular segments crossing at origin
    cross = taxi_router._segment_intersection(
        0.0, -1.0, 0.0, 1.0,   # vertical in (lat,lon): lon 0, lat -1..1
        -1.0, 0.0, 1.0, 0.0,   # horizontal
    )
    assert cross is not None
    lat, lon = cross
    assert lat == pytest.approx(0.0, abs=1e-6)
    assert lon == pytest.approx(0.0, abs=1e-6)


def test_segment_intersection_parallel_returns_none():
    cross = taxi_router._segment_intersection(
        0.0, 0.0, 0.0, 1.0,
        1.0, 0.0, 1.0, 1.0,
    )
    assert cross is None


def test_segment_intersection_outside_range_returns_none():
    # Segments don't actually cross within their extents
    cross = taxi_router._segment_intersection(
        0.0, 0.0, 0.0, 1.0,
        5.0, 0.0, 6.0, 0.0,
    )
    assert cross is None


def test_snap_to_nearest_node_within_range():
    nodes = {"A": (0.0, 0.0), "B": (0.01, 0.01)}
    assert taxi_router._snap_to_nearest_node(nodes, 0.0001, 0.0001) == "A"


def test_snap_to_nearest_node_beyond_range():
    nodes = {"A": (0.0, 0.0)}
    assert taxi_router._snap_to_nearest_node(nodes, 0.1, 0.1, max_dist_m=100.0) is None


def test_snap_to_nearest_node_empty():
    assert taxi_router._snap_to_nearest_node({}, 0.0, 0.0) is None


# --- GeoJSON loading / graph building (requires HUEN.geojson) ---


@pytest.mark.skipif(not HAS_GEOJSON, reason="HUEN.geojson not present")
def test_load_geojson_graph_returns_edges(graph):
    assert graph["edges"], "expected edges to be built"
    assert graph["nodes"], "expected nodes to be built"


@pytest.mark.skipif(not HAS_GEOJSON, reason="HUEN.geojson not present")
def test_graph_edges_have_expected_shape(graph):
    for edge in graph["edges"][:50]:
        assert len(edge) >= 4
        u, v, _ref, is_rwy = edge[0], edge[1], edge[2], edge[3]
        assert u in graph["nodes"] and v in graph["nodes"]
        assert isinstance(is_rwy, bool)


@pytest.mark.skipif(not HAS_GEOJSON, reason="HUEN.geojson not present")
def test_graph_holding_points_have_is_runway(graph):
    for hp in graph.get("holding_points", []):
        assert "is_runway" in hp
        assert isinstance(hp["is_runway"], bool)


@pytest.mark.skipif(not HAS_GEOJSON, reason="HUEN.geojson not present")
def test_graph_parking_has_heading_field(graph):
    for spot in graph.get("parking", []):
        assert "heading" in spot


# --- Routing tests (require GeoJSON) ---


@pytest.mark.skipif(not HAS_GEOJSON, reason="HUEN.geojson not present")
def test_departure_gate7_to_rwy17():
    route = taxi_router.find_shortest_taxi_route("HUEN", *GATE_7, RWY_17_THRESH)
    assert route, "expected a non-empty route"
    assert route[-1].startswith("HOLD SHORT RWY 17") or "HOLD SHORT" in route[-1]


@pytest.mark.skipif(not HAS_GEOJSON, reason="HUEN.geojson not present")
def test_departure_gate51_to_rwy35():
    route = taxi_router.find_shortest_taxi_route("HUEN", *GATE_51, RWY_35_THRESH)
    assert route
    assert "HOLD SHORT RWY 35" in " ".join(route) or route[-1].startswith("HOLD SHORT RWY 35")


@pytest.mark.skipif(not HAS_GEOJSON, reason="HUEN.geojson not present")
def test_departure_apron2_to_rwy30():
    route = taxi_router.find_shortest_taxi_route("HUEN", *GATE_2_APRON2, RWY_30_THRESH)
    assert route
    assert "HOLD SHORT RWY 30" in " ".join(route) or route[-1].startswith("HOLD SHORT RWY 30")


@pytest.mark.skipif(not HAS_GEOJSON, reason="HUEN.geojson not present")
def test_arrival_rwy35_to_gate7():
    route = taxi_router.find_taxi_to_apron("HUEN", 0.029831, 32.439789, "taxi to gate 7", active_rwy_id="35")
    assert route, "expected a route to gate 7"


@pytest.mark.skipif(not HAS_GEOJSON, reason="HUEN.geojson not present")
def test_arrival_rwy12_to_apron2():
    route = taxi_router.find_taxi_to_apron("HUEN", 0.044957, 32.450836, "request taxi to apron 2", active_rwy_id="12")
    assert route


# --- Edge cases for find_taxi_to_apron ---


def test_find_taxi_to_apron_empty_request_returns_shortest_apron_or_empty(monkeypatch):
    # Patch the (slow, I/O-bound) graph loader to an empty graph so the fallback is
    # fast and deterministic; the point is that it must not crash and returns a list.
    monkeypatch.setattr(taxi_router, "get_taxi_graph", lambda *a, **k: {"parking": [], "aprons": []})
    result = taxi_router.find_taxi_to_apron("ZZZZ", 0.0, 0.0, "")
    assert isinstance(result, list)


def test_find_taxi_to_apron_unknown_icao_empty_list(monkeypatch):
    monkeypatch.setattr(taxi_router, "get_taxi_graph", lambda *a, **k: {"parking": [], "aprons": []})
    result = taxi_router.find_taxi_to_apron("ZZZZZZ", 0.0, 0.0, "taxi to gate 1")
    # Unknown/no graph -> empty list (no crash)
    assert isinstance(result, list)


def test_find_shortest_taxi_route_empty_target():
    assert taxi_router.find_shortest_taxi_route("HUEN", 0.0, 0.0, {}) == []


def test_find_shortest_taxi_route_missing_lat():
    assert taxi_router.find_shortest_taxi_route("HUEN", 0.0, 0.0, {"id": "17"}) == []


# --- _request_matches helper ---


def test_request_matches_simple():
    assert taxi_router._request_matches("TAXI TO GATE 7", "GATE 7")
    assert not taxi_router._request_matches("TAXI TO GATE 71", "GATE 7")


def test_request_matches_multiword_prefix():
    assert not taxi_router._request_matches("GATE 71", "GATE 7")
    assert taxi_router._request_matches("GATE 7", "GATE 7")


def test_request_matches_empty():
    assert not taxi_router._request_matches("", "GATE 7")
    assert not taxi_router._request_matches("GATE 7", "")


def test_request_matches_case_insensitive_target_upper():
    # Target is expected already uppercase by callers, but helper is case-sensitive; verify contract.
    assert taxi_router._request_matches("GATE 7", "GATE 7")
    assert not taxi_router._request_matches("gate 7", "GATE 7")


# --- Synthetic graph for heading / occupancy routing ---


def _taxi_graph():
    """Two routes out of node A: A->N->G (north, taxiway A) and A->S->G (south, taxiway B)."""
    return {
        "nodes": {
            "A": (0.0, 0.0),
            "N": (0.001, 0.0),
            "S": (-0.001, 0.0),
            "G": (0.0, 0.002),
        },
        "edges": [
            ["A", "N", "A", False, False],
            ["N", "G", "A", False, False],
            ["A", "S", "B", False, False],
            ["S", "G", "B", False, False],
        ],
        "aprons": [{"lat": 0.0, "lon": 0.002, "name": "APRON"}],
    }


def test_bearing_and_turn_angle():
    # Bearing north is 0 (lat increases), east is 90 (lon increases), south is 180.
    assert taxi_router._bearing(0.0, 0.0, 0.001, 0.0) == pytest.approx(0.0, abs=0.5)
    assert taxi_router._bearing(0.0, 0.0, 0.0, 0.001) == pytest.approx(90.0, abs=0.5)
    assert taxi_router._bearing(0.0, 0.0, -0.001, 0.0) == pytest.approx(180.0, abs=0.5)
    # Smallest signed angle: north->south is 180, north->east is +90, wraps through north.
    assert abs(taxi_router._turn_angle(0.0, 180.0)) == pytest.approx(180.0)
    assert taxi_router._turn_angle(0.0, 90.0) == pytest.approx(90.0)
    assert taxi_router._turn_angle(0.0, -90.0) == pytest.approx(-90.0)
    assert taxi_router._turn_angle(350.0, 10.0) == pytest.approx(20.0)   # short way through north
    assert taxi_router._turn_angle(10.0, 350.0) == pytest.approx(-20.0)


def test_run_dijkstra_heading_guard_avoids_backward_first_leg(monkeypatch):
    graph = _taxi_graph()
    # Facing north: the south exit (taxiway B) requires a 180, so it is skipped.
    north = taxi_router._run_dijkstra(graph, 0.0, 0.0, 0.0, 0.002, ac_heading=0.0)
    assert "A" in north and "B" not in north, north
    # Facing south: the north exit (taxiway A) is skipped.
    south = taxi_router._run_dijkstra(graph, 0.0, 0.0, 0.0, 0.002, ac_heading=180.0)
    assert "B" in south and "A" not in south, south


def test_find_taxi_to_apron_heading_avoids_turnaround(monkeypatch):
    graph = _taxi_graph()
    monkeypatch.setattr(taxi_router, "get_taxi_graph", lambda *a, **k: graph)
    # Facing north: routed out the north taxiway A, not the south taxiway B.
    route = taxi_router.find_taxi_to_apron("X", 0.0, 0.0, "", ac_heading=0.0)
    assert route and "A" in route and "B" not in route, route
    # Facing south: routed out taxiway B instead.
    route = taxi_router.find_taxi_to_apron("X", 0.0, 0.0, "", ac_heading=180.0)
    assert route and "B" in route and "A" not in route, route


def test_find_taxi_to_apron_occupied_avoided_when_alternative_exists(monkeypatch):
    graph = _taxi_graph()
    monkeypatch.setattr(taxi_router, "get_taxi_graph", lambda *a, **k: graph)
    # Heading east keeps both exits within the turn limit; taxiway A is occupied so B is used.
    route = taxi_router.find_taxi_to_apron("X", 0.0, 0.0, "", ac_heading=90.0, occupied={"A"})
    assert route and "B" in route and "A" not in route, route


def test_occupied_taxiway_refs_snaps_positions():
    graph = {
        "nodes": {"N1": (0.0, 0.0), "N2": (0.0, 0.001)},
        "edges": [["N1", "N2", "A", False, False]],
    }
    # Right on the taxiway segment.
    assert taxi_router.occupied_taxiway_refs(graph, [(0.0, 0.0005)]) == {"A"}
    # Far from any taxiway.
    assert taxi_router.occupied_taxiway_refs(graph, [(1.0, 1.0)]) == set()
    # Empty positions.
    assert taxi_router.occupied_taxiway_refs(graph, []) == set()
    # Runway segments are ignored.
    rwy_graph = {
        "nodes": {"N1": (0.0, 0.0), "N2": (0.0, 0.001)},
        "edges": [["N1", "N2", "RWY 17", True, False]],
    }
    assert taxi_router.occupied_taxiway_refs(rwy_graph, [(0.0, 0.0005)]) == set()
