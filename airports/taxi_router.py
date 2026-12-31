import heapq
import json
import math
import os
import re
import time
import requests
from airports.groundnet_loader import find_fg_groundnet, load_groundnet_graph
from config import cfg
from typing import Any

GRAPH_CACHE_FILE = os.path.join(cfg.cache_dir, "taxi_graph_cache.json")
CUSTOM_GEOJSON_DIR = os.path.join(cfg.cache_dir, "airports")

OVERPASS_MIRRORS = cfg.network.overpass_mirrors
_FAILED_ICAO_TIMESTAMPS: dict[str, float] = {}
RETRY_COOLDOWN_SEC = 300.0

# Taxi-to-apron (arrival) routing guards. This is never a pushback, so the first taxiway
# entered must be generally ahead of the aircraft: a leg that requires a U-turn / 360 is
# skipped. Occupied taxiways are avoided when an unoccupied alternative exists.
MAX_INITIAL_TURN = 135.0      # first leg may not be more than this far behind the heading
OCCUPIED_PENALTY = 100.0      # occupied taxiway edges are this much costlier
OCCUPIED_SNAP_M = 40.0        # within this distance of a taxiway segment counts as occupied
CHANGE_PENALTY_M = 60.0       # each change of taxiway costs this much, so no zig-zags to save a few metres


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _node_id(lat: float, lon: float) -> str:
    return f"{lat:.6f},{lon:.6f}"


def _request_matches(phrase: str, target: str) -> bool:
    """True if `target` appears in `phrase` as a standalone token/phrase, not a prefix of a longer token.

    Handles multi-word targets like 'GATE 7' so it matches 'TAXI TO GATE 7' but not 'GATE 71'.
    """
    if not target:
        return False
    pattern = r"(?<![A-Za-z0-9])" + re.escape(target) + r"(?![A-Za-z0-9])"
    return re.search(pattern, phrase) is not None


def _project_point_to_segment(
    plat: float, plon: float, alat: float, alon: float, blat: float, blon: float
) -> tuple[float, float]:
    cos_lat = math.cos(math.radians((alat + blat) * 0.5))
    ax, ay = alon * cos_lat, alat
    bx, by = blon * cos_lat, blat
    px, py = plon * cos_lat, plat

    dx, dy = bx - ax, by - ay
    len_sq = dx * dx + dy * dy
    if len_sq == 0.0:
        return 0.0, _haversine_m(plat, plon, alat, alon)

    t = ((px - ax) * dx + (py - ay) * dy) / len_sq
    t_clamped = max(0.0, min(1.0, t))
    proj_lat = alat + t_clamped * (blat - alat)
    proj_lon = alon + t_clamped * (blon - alon)
    return t, _haversine_m(plat, plon, proj_lat, proj_lon)


def _bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compass bearing from (lat1, lon1) to (lat2, lon2), degrees clockwise from north."""
    cos_lat = math.cos(math.radians((lat1 + lat2) * 0.5))
    ax, ay = lon1 * cos_lat, lat1
    bx, by = lon2 * cos_lat, lat2
    return math.degrees(math.atan2(bx - ax, by - ay)) % 360.0


def _turn_angle(h1: float, h2: float) -> float:
    """Signed smallest angle from heading h1 to h2, in (-180, 180]."""
    return (h2 - h1 + 540.0) % 360.0 - 180.0


def _segment_intersection(
    a1_lat: float, a1_lon: float, a2_lat: float, a2_lon: float,
    b1_lat: float, b1_lon: float, b2_lat: float, b2_lon: float,
) -> tuple[float, float] | None:
    dx1, dy1 = a2_lon - a1_lon, a2_lat - a1_lat
    dx2, dy2 = b2_lon - b1_lon, b2_lat - b1_lat
    denom = dx1 * dy2 - dy1 * dx2
    if abs(denom) < 1e-12:
        return None

    t = ((b1_lon - a1_lon) * dy2 - (b1_lat - a1_lat) * dx2) / denom
    u = ((b1_lon - a1_lon) * dy1 - (b1_lat - a1_lat) * dx1) / denom

    if 0.0 < t < 1.0 and 0.0 < u < 1.0:
        return (a1_lat + t * dy1, a1_lon + t * dx1)
    return None


def _snap_to_nearest_node(nodes: dict, lat: float, lon: float, max_dist_m: float = 35.0) -> str | None:
    if not nodes:
        return None
    best_id = min(nodes.keys(), key=lambda nid: _haversine_m(lat, lon, nodes[nid][0], nodes[nid][1]))
    if _haversine_m(lat, lon, nodes[best_id][0], nodes[best_id][1]) <= max_dist_m:
        return best_id
    return None


def _load_geojson_graph(filepath: str, junction_tolerance_m: float = 25.0) -> dict:
    with open(filepath, "r", encoding="utf-8") as f:
        data = json.load(f)

    graph: dict[str, Any] = {"nodes": {}, "edges": [], "aprons": [], "parking": [], "holding_points": []}
    raw_lines = []
    pending_points = []
    candidate_junctions = []

    for feat in data.get("features", []):
        geom = feat.get("geometry") or {}
        props = feat.get("properties") or {}
        gtype = geom.get("type")
        coords = geom.get("coordinates") or []
        aeroway = (props.get("aeroway") or "").strip().lower()

        if gtype == "LineString" and len(coords) >= 2:
            raw_ref = str(props.get("ref") or "").strip().upper()
            is_rwy = (aeroway == "runway")
            is_taxilane = (aeroway == "taxilane")
            ref = f"RWY {raw_ref}" if (is_rwy and raw_ref) else ("" if is_taxilane else raw_ref)

            ow_val = props.get("one-way", props.get("oneway", False))
            is_oneway = ow_val if isinstance(ow_val, bool) else str(ow_val).strip().lower() in ("true", "1", "yes")

            pts = [(lat, lon) for lon, lat in coords]
            raw_lines.append((pts, ref, is_rwy, is_oneway))
            candidate_junctions.extend(pts)

        elif gtype == "Polygon" and aeroway == "apron" and coords:
            ring = coords[0][:-1] if len(coords[0]) > 1 else coords[0]
            if ring:
                c_lat = sum(pt[1] for pt in ring) / len(ring)
                c_lon = sum(pt[0] for pt in ring) / len(ring)
                apron_name = str(props.get("apron") or props.get("name") or "").strip()
                graph["aprons"].append({
                    "lat": c_lat,
                    "lon": c_lon,
                    "name": apron_name,
                    "size": len(ring),
                })

        elif gtype == "Point" and len(coords) >= 2:
            raw_ref = str(props.get("ref") or "").strip().upper()
            pending_points.append((aeroway, raw_ref, props, coords[1], coords[0]))
            candidate_junctions.append((coords[1], coords[0]))

    all_segments = []
    for pts, _, _, _ in raw_lines:
        for i in range(len(pts) - 1):
            all_segments.append((pts[i], pts[i + 1]))

    for i in range(len(all_segments)):
        (a1_lat, a1_lon), (a2_lat, a2_lon) = all_segments[i]
        for j in range(i + 1, len(all_segments)):
            (b1_lat, b1_lon), (b2_lat, b2_lon) = all_segments[j]
            cross = _segment_intersection(a1_lat, a1_lon, a2_lat, a2_lon, b1_lat, b1_lon, b2_lat, b2_lon)
            if cross:
                candidate_junctions.append(cross)

    for pts, ref, is_rwy, is_oneway in raw_lines:
        expanded_pts = [pts[0]]
        for i in range(len(pts) - 1):
            alat, alon = pts[i]
            blat, blon = pts[i + 1]
            splits = []

            for plat, plon in candidate_junctions:
                if (plat == alat and plon == alon) or (plat == blat and plon == blon):
                    continue
                t, dist_m = _project_point_to_segment(plat, plon, alat, alon, blat, blon)
                if 0.0 < t < 1.0 and dist_m <= junction_tolerance_m:
                    splits.append((t, plat, plon))

            splits.sort(key=lambda item: item[0])
            for _, slat, slon in splits:
                expanded_pts.append((slat, slon))
            expanded_pts.append((blat, blon))

        prev_nid = None
        for lat, lon in expanded_pts:
            nid = _node_id(lat, lon)
            graph["nodes"][nid] = [lat, lon]
            if prev_nid and prev_nid != nid:
                graph["edges"].append([prev_nid, nid, ref, is_rwy, is_oneway])
            prev_nid = nid

    for aeroway, raw_ref, props, lat, lon in pending_points:
        snapped_nid = _snap_to_nearest_node(graph["nodes"], lat, lon)
        if aeroway == "parking_position":
            graph["parking"].append({
                "name": raw_ref,
                "apron": str(props.get("apron") or "").strip(),
                "lat": lat,
                "lon": lon,
                "heading": float(props.get("heading", 0.0)) if props.get("heading") is not None else None,
                "node_id": snapped_nid,
            })
        elif aeroway == "holding_position":
            graph["holding_points"].append({
                "ref": raw_ref,
                "runway": str(props.get("runway") or "").strip(),
                "is_runway": False,
                "lat": lat,
                "lon": lon,
                "node_id": snapped_nid,
            })

    return graph


def get_sim_graph(icao: str) -> dict | None:
    """AI traffic only: the network that matches the scenery you see. No chart/OSM fallback."""
    path = find_fg_groundnet((icao or "").upper())
    if path is None:
        return None
    try:
        graph = load_groundnet_graph(path)
    except Exception as e:
        print(f"[Taxi Graph Error]: Failed loading groundnet {path}: {e}")
        return None
    return graph if graph.get("edges") else None


def get_taxi_graph(icao: str, lat: float, lon: float) -> dict:
    """Instructions to the user: hand-mapped chart first, then scenery, then OSM."""
    icao = (icao or "").upper()

    # 1. Hand-mapped GeoJSON from real charts (cache_dir/airports/<ICAO>.geojson)
    geojson_path = os.path.join(CUSTOM_GEOJSON_DIR, f"{icao}.geojson")
    if os.path.isfile(geojson_path):
        try:
            graph = _load_geojson_graph(geojson_path)
            if graph.get("edges"):
                return graph
        except Exception as e:
            print(f"[Taxi Graph Error]: Failed loading {geojson_path}: {e}")

    # 2. FlightGear's own groundnet
    sim_graph = get_sim_graph(icao)
    if sim_graph:
        return sim_graph

    # 3. Check cached Overpass OSM graph
    cache = {}
    if os.path.isfile(GRAPH_CACHE_FILE):
        try:
            with open(GRAPH_CACHE_FILE, "r", encoding="utf-8") as f:
                cache = json.load(f)
        except Exception:
            pass

    if (
        icao in cache
        and cache[icao].get("edges")
        and len(cache[icao]["edges"][0]) >= 4
        and "aprons" in cache[icao]
    ):
        return cache[icao]

    # 4. Query Overpass API as final fallback
    last_fail = _FAILED_ICAO_TIMESTAMPS.get(icao, 0.0)
    if time.time() - last_fail < RETRY_COOLDOWN_SEC:
        return {"nodes": {}, "edges": [], "aprons": []}

    query = f"""
    [out:json][timeout:6];
    way(around:3500,{lat},{lon})["aeroway"~"taxiway|apron|runway"];
    (._;>;);
    out body;
    """
    graph = {"nodes": {}, "edges": [], "aprons": []}

    for mirror in OVERPASS_MIRRORS:
        try:
            r = requests.post(mirror, data={"data": query}, timeout=5.0)
            if r.status_code == 200 and r.text.strip().startswith("{"):
                elements = r.json().get("elements", [])
                for el in elements:
                    if el["type"] == "node":
                        graph["nodes"][str(el["id"])] = [el["lat"], el["lon"]]

                for el in elements:
                    if el["type"] == "way":
                        tags = el.get("tags", {})
                        aeroway = tags.get("aeroway", "")
                        is_rwy = (aeroway == "runway")
                        raw_ref = tags.get("ref", "").strip().upper()

                        if "(X)" in raw_ref or tags.get("disused") == "yes":
                            continue

                        nds = [str(n) for n in el.get("nodes", [])]

                        if aeroway == "apron":
                            coords = [graph["nodes"][n] for n in nds if n in graph["nodes"]]
                            if coords:
                                c_lat = sum(c[0] for c in coords) / len(coords)
                                c_lon = sum(c[1] for c in coords) / len(coords)
                                apron_name = tags.get("name", "").strip()
                                graph["aprons"].append({
                                    "lat": c_lat,
                                    "lon": c_lon,
                                    "name": apron_name,
                                    "size": len(coords),
                                })

                        ref = f"RWY {raw_ref}" if (is_rwy and raw_ref) else raw_ref
                        is_oneway = tags.get("oneway") == "yes"
                        for i in range(len(nds) - 1):
                            graph["edges"].append([nds[i], nds[i + 1], ref, is_rwy, is_oneway])
                if graph["edges"]:
                    break
        except Exception:
            continue

    if graph["edges"]:
        cache[icao] = graph
        try:
            tmp: str = f"{GRAPH_CACHE_FILE}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cache, f)
            os.replace(tmp, GRAPH_CACHE_FILE)  # rename() fails on Windows if the file exists
        except Exception:
            pass
    else:
        _FAILED_ICAO_TIMESTAMPS[icao] = time.time()
        print(f"[Taxi Graph Info]: OSM taxiways unavailable for {icao}; using direct runway routing.")

    return graph


def find_nearest_taxiway(graph: dict, ac_lat: float, ac_lon: float) -> tuple[str | None, str]:
    nodes = graph.get("nodes", {})
    edges = graph.get("edges", [])
    twy_nodes = {}

    for edge in edges:
        u, v, ref, is_rwy = edge[0], edge[1], edge[2], edge[3]
        if not is_rwy:
            if u in nodes and (u not in twy_nodes or ref):
                twy_nodes[u] = ref
            if v in nodes and (v not in twy_nodes or ref):
                twy_nodes[v] = ref

    if not twy_nodes:
        return None, ""

    nearest_node = min(
        twy_nodes.keys(),
        key=lambda n: _haversine_m(ac_lat, ac_lon, nodes[n][0], nodes[n][1]),
    )
    return nearest_node, twy_nodes[nearest_node]

def _run_dijkstra(
    graph: dict,
    ac_lat: float,
    ac_lon: float,
    goal_lat: float,
    goal_lon: float,
    active_rwy_id: str = "",
    is_departure: bool = True,
    ac_heading: float | None = None,
    occupied: set[str] | None = None,
) -> list[str]:
    nodes = graph.get("nodes", {})
    edges = graph.get("edges", [])
    if not nodes or not edges:
        return []

    target_id = active_rwy_id.upper()

    adj: dict[str, list] = {nid: [] for nid in nodes}
    for edge in edges:
        u, v, ref, is_rwy = edge[0], edge[1], edge[2], edge[3]
        is_oneway = edge[4] if len(edge) > 4 else False

        if u in nodes and v in nodes:
            dist = _haversine_m(nodes[u][0], nodes[u][1], nodes[v][0], nodes[v][1])
            if is_rwy and target_id and target_id in ref.replace("RWY ", "").split("/"):
                weight = dist * 5000.0
            elif is_rwy:
                weight = dist * 2.5
            elif not ref:
                weight = dist * 1.3
            else:
                weight = dist

            adj[u].append((v, weight, dist, ref, is_rwy, is_oneway))
            if not is_oneway:
                adj[v].append((u, weight, dist, ref, is_rwy, is_oneway))

    connected = [nid for nid, nbrs in adj.items() if nbrs]
    if not connected:
        return []

    start_node, start_twy = find_nearest_taxiway(graph, ac_lat, ac_lon)
    if not start_node:
        start_node = min(connected, key=lambda n: _haversine_m(ac_lat, ac_lon, nodes[n][0], nodes[n][1]))

    goal_node = min(connected, key=lambda n: _haversine_m(goal_lat, goal_lon, nodes[n][0], nodes[n][1]))

    # Trivial case: aircraft is already on the goal node (no movement needed).
    if start_node == goal_node:
        if start_twy:
            return [start_twy]
        return []

    hold_by_node = {}
    for hp in graph.get("holding_points", []):
        nid = hp.get("node_id")
        if nid:
            hold_by_node[nid] = hp

    # Seed the search with the first taxiway ref so route reconstruction has a starting step.
    seed_steps = [(start_twy, 0.0, False, start_node, False)] if start_twy else [("", 0.0, False, start_node, False)]
    pq = [(0.0, start_node, seed_steps)]
    visited = set()
    while pq:
        cost, curr, steps = heapq.heappop(pq)
        if curr == goal_node:
            truncated_steps = []
            hold_instruction = None
            hold_ref = ""

            if is_departure and target_id:
                last_hold_idx = None
                last_hold_hp = None
                for idx, (ref, _, rwy_flag, nid, is_ow) in enumerate(steps):
                    if rwy_flag and target_id in ref.replace("RWY ", "").split("/"):
                        break
                    hp = hold_by_node.get(nid)
                    if hp and target_id in (hp.get("runway") or "").split("/"):
                        if is_ow and hp.get("ref", "") != ref:
                            continue
                        last_hold_idx = idx
                        last_hold_hp = hp

                if last_hold_idx is not None and last_hold_hp is not None:
                    truncated_steps = steps[: last_hold_idx + 1]
                    hold_ref = last_hold_hp.get("ref", "").upper()
                    if hold_ref.startswith("HP-"):
                        hold_ref = ""      # loader placeholder, not a real name
                    hold_instruction = (
                        f"HOLD SHORT RWY {target_id} AT {hold_ref}" if hold_ref else f"HOLD SHORT RWY {target_id}"
                    )
                else:
                    truncated_steps = steps
            else:
                for idx, (ref, _, rwy_flag, nid, _) in enumerate(steps):
                    truncated_steps.append(steps[idx])
                    hp = hold_by_node.get(nid)
                    if hp:
                        hp_rwys = (hp.get("runway") or "").split("/")
                        if target_id and target_id in hp_rwys:
                            continue
                        cross_rwy = hp.get("runway") or ""
                        hold_ref = hp.get("ref", "").upper()
                        if not cross_rwy:
                            continue                # no runway name, nothing sensible to say
                        if hold_ref.startswith("HP-"):
                            hold_ref = ""
                        hold_instruction = (
                            f"HOLD SHORT RWY {cross_rwy} AT {hold_ref}" if hold_ref else f"HOLD SHORT RWY {cross_rwy}"
                        )
                        break

            merged: list[list[Any]] = []
            for ref, d, rwy_flag, _, _ in truncated_steps:
                if not ref:
                    continue
                if merged and merged[-1][0] == ref:
                    merged[-1][1] += d
                else:
                    merged.append([ref, d, rwy_flag])

            if len(merged) > 1 and not merged[0][2] and merged[0][1] < 35.0:
                merged.pop(0)

            clean_route: list[str] = []
            for ref, total_dist, rwy_flag in merged:
                if rwy_flag and ref.startswith("RWY "):
                    rwy_num = ref.replace("RWY ", "")
                    if target_id and target_id in rwy_num.split("/"):
                        break
                    clean_route.append(f"TAXI RWY {rwy_num}" if total_dist >= 120.0 else f"CROSS RWY {rwy_num}")
                else:
                    clean_route.append(ref)

            deduped: list[str] = []
            for step in clean_route:
                if len(deduped) >= 2 and deduped[-2] == step and not deduped[-1].startswith(("CROSS ", "TAXI ")):
                    deduped.pop()
                elif not deduped or deduped[-1] != step:
                    deduped.append(step)

            if hold_instruction:
                if deduped and hold_ref and deduped[-1].upper() == hold_ref:
                    deduped[-1] = hold_instruction
                else:
                    deduped.append(hold_instruction)
            return deduped

        prev_ref = next((s[0] for s in reversed(steps) if s[0]), "")
        if (curr, prev_ref) in visited:
            continue
        visited.add((curr, prev_ref))
        for nxt, w, raw_dist, ref, is_rwy, is_oneway in adj[curr]:
            if all(step[3] != nxt for step in steps):             # no loops
                # Not a pushback: the first taxiway entered must be ahead of the aircraft.
                # A leg that requires a U-turn / 360 is skipped entirely.
                if ac_heading is not None and curr == start_node:
                    brg = _bearing(
                        nodes[curr][0], nodes[curr][1], nodes[nxt][0], nodes[nxt][1],
                    )
                    if abs(_turn_angle(ac_heading, brg)) > MAX_INITIAL_TURN:
                        continue
                weight = w
                if ref and prev_ref and ref != prev_ref:
                    weight += CHANGE_PENALTY_M
                if occupied is not None:
                    key = (ref or "").upper().strip()
                    if key and not key.startswith("RWY ") and key in occupied:
                        weight += w * (OCCUPIED_PENALTY - 1.0)
                next_steps = steps + [(ref, raw_dist, is_rwy, nxt, is_oneway)]
                heapq.heappush(pq, (cost + weight, nxt, next_steps))

    return []


def find_shortest_taxi_route(icao: str, ac_lat: float, ac_lon: float, target_rwy: dict) -> list[str]:
    if not target_rwy or "lat" not in target_rwy:
        return []
    graph = get_taxi_graph(icao, ac_lat, ac_lon)
    return _run_dijkstra(
        graph,
        ac_lat,
        ac_lon,
        target_rwy["lat"],
        target_rwy["lon"],
        active_rwy_id=str(target_rwy.get("id", "")),
        is_departure=True,
    )


def choose_stand(icao: str, lat: float, lon: float, request: str, taken=()) -> tuple[dict | None, str]:
    """(free stand for the user, name of the stand they asked for if it is taken).

    Order of preference: the stand asked for, the apron asked for, the nearest free stand.
    `taken` is (lat, lon) of every stand or aircraft in use. None if the apron asked for is full."""
    req = request.upper()
    stands = [s for s in get_taxi_graph(icao, lat, lon).get("parking", []) if s.get("name")]

    def free(s):
        return all(_haversine_m(s["lat"], s["lon"], a, o) > 30.0 for a, o in taken)

    def nearest(options):
        return min((s for s in options if free(s)), default=None,
                   key=lambda s: _haversine_m(lat, lon, s["lat"], s["lon"]))

    named = [s for s in stands if _request_matches(req, s["name"].upper())]
    if named:
        wanted = max(named, key=lambda s: len(s["name"]))
        if free(wanted):
            return wanted, ""
        same = [s for s in stands if s.get("apron") == wanted.get("apron")]
        return nearest(same) or nearest(stands), wanted["name"]
    apron = [s for s in stands if s.get("apron") and _request_matches(req, s["apron"].upper())]
    return nearest(apron or stands), ""


def find_taxi_to_apron(
    icao: str,
    ac_lat: float,
    ac_lon: float,
    pilot_request: str = "",
    active_rwy_id: str = "",
    ac_heading: float | None = None,
    occupied: set[str] | None = None,
    goal: dict | None = None,
) -> list[str]:
    graph = get_taxi_graph(icao, ac_lat, ac_lon)
    req = pilot_request.upper()

    def route_to(glat: float, glon: float) -> list[str]:
        route = _run_dijkstra(
            graph,
            ac_lat,
            ac_lon,
            glat,
            glon,
            active_rwy_id=active_rwy_id,
            is_departure=False,
            ac_heading=ac_heading,
            occupied=occupied,
        )
        # No taxiway ahead fits the heading: fall back to the best available route
        # rather than leaving the pilot with no taxi instruction at all.
        if not route and ac_heading is not None:
            route = _run_dijkstra(
                graph,
                ac_lat,
                ac_lon,
                glat,
                glon,
                active_rwy_id=active_rwy_id,
                is_departure=False,
                ac_heading=None,
                occupied=occupied,
            )
        return route

    if goal:                        # a particular stand: by position, as names can repeat
        return route_to(goal["lat"], goal["lon"])

    # Match parking spots on a longest-first basis so "GATE 7" wins over "GATE 71" etc.
    parking_spots = [s for s in graph.get("parking", []) if s.get("name") and _request_matches(req, s["name"].upper())]
    if parking_spots:
        best = max(
            parking_spots,
            key=lambda s: len(s["name"].upper()) - _haversine_m(ac_lat, ac_lon, s["lat"], s["lon"]) / 1e6,
        )
        return route_to(best["lat"], best["lon"])

    aprons = graph.get("aprons", [])
    if not aprons:
        return []

    candidates = [a for a in aprons if _haversine_m(ac_lat, ac_lon, a["lat"], a["lon"]) > 120.0] or aprons

    chosen = None
    matched = [a for a in candidates if a.get("name") and _request_matches(req, a["name"].upper())]
    if matched:
        chosen = max(matched, key=lambda a: len(a["name"].upper()))
    else:
        # compass words work at any airport; otherwise take the nearest apron
        compass = {"EAST": (max, "lon"), "WEST": (min, "lon"), "NORTH": (max, "lat"), "SOUTH": (min, "lat")}
        word = next((w for w in compass if _request_matches(req, w)), None)
        if word:
            pick, axis = compass[word]
            chosen = pick(candidates, key=lambda a: a[axis])
        else:
            chosen = min(candidates, key=lambda a: _haversine_m(ac_lat, ac_lon, a["lat"], a["lon"]))

    return route_to(chosen["lat"], chosen["lon"])


def occupied_taxiway_refs(graph: dict, positions) -> set[str]:
    """Cleaned taxiway refs within OCCUPIED_SNAP_M of any ground aircraft position.

    `positions` is an iterable of (lat, lon). Runway segments are ignored. Used to keep
    the pilot off a taxiway that is already occupied (head-to-head protection).
    """
    nodes = graph.get("nodes", {})
    edges = graph.get("edges", [])
    if not nodes or not edges or not positions:
        return set()
    occupied = set()
    for lat, lon in positions:
        best_dist, best_ref = math.inf, None
        for u, v, ref, is_rwy, _is_oneway in edges:
            if u not in nodes or v not in nodes or is_rwy or not ref:
                continue
            d = _project_point_to_segment(
                lat, lon, nodes[u][0], nodes[u][1], nodes[v][0], nodes[v][1],
            )[1]
            if d < best_dist:
                best_dist, best_ref = d, (ref or "").upper().strip()
        if best_ref is not None and best_dist <= OCCUPIED_SNAP_M:
            occupied.add(best_ref)
    return occupied
