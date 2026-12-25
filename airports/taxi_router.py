import heapq
import json
import math
import os
import time
import requests
from config import cfg

GRAPH_CACHE_FILE = os.path.join(cfg.cache_dir, "taxi_graph_cache.json")
CUSTOM_GEOJSON_DIR = os.path.join(cfg.cache_dir, "airports")

OVERPASS_MIRRORS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://ovp.dresel.systems/api-af/interpreter",
]
# Session cooldown so an offline/busy Overpass API never blocks radio calls repeatedly
_FAILED_ICAO_TIMESTAMPS: dict[str, float] = {}
RETRY_COOLDOWN_SEC = 300.0


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _node_id(lat: float, lon: float) -> str:
    return f"{lat:.6f},{lon:.6f}"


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


def _segment_intersection(
    a1_lat: float, a1_lon: float, a2_lat: float, a2_lon: float,
    b1_lat: float, b1_lon: float, b2_lat: float, b2_lon: float,
) -> tuple[float, float] | None:
    """Returns (lat, lon) if two line segments cross each other strictly in the middle."""
    dx1, dy1 = a2_lon - a1_lon, a2_lat - a1_lat
    dx2, dy2 = b2_lon - b1_lon, b2_lat - b1_lat
    denom = dx1 * dy2 - dy1 * dx2
    if abs(denom) < 1e-12:
        return None  # Parallel or collinear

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

    graph = {"nodes": {}, "edges": [], "aprons": [], "parking": [], "holding_points": []}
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

    # Find all X-intersections where two segments cross without sharing a vertex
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

    # Automatically split straight segments where side taxiways/taxilanes/runways meet them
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
                "node_id": snapped_nid,
            })
        elif aeroway == "holding_position":
            graph["holding_points"].append({
                "ref": raw_ref,
                "runway": str(props.get("runway") or "").strip(),
                "lat": lat,
                "lon": lon,
                "node_id": snapped_nid,
            })

    return graph


def get_taxi_graph(icao: str, lat: float, lon: float) -> dict:
    icao = (icao or "").upper()

    # 1. Check local hand-mapped GeoJSON first (e.g., cache_dir/airports/HUEN.geojson)
    geojson_path = os.path.join(CUSTOM_GEOJSON_DIR, f"{icao}.geojson")
    if os.path.isfile(geojson_path):
        try:
            graph = _load_geojson_graph(geojson_path)
            if graph.get("edges"):
                return graph
        except Exception as e:
            print(f"[Taxi Graph Error]: Failed loading {geojson_path}: {e}")

    # 2. Check cached Overpass OSM graph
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

    # 3. Query Overpass API as fallback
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
            with open(GRAPH_CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(cache, f)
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

    # Include both named taxiways and unnamed taxilanes so parked aircraft snap to their stand lane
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
) -> list[str]:
    nodes = graph.get("nodes", {})
    edges = graph.get("edges", [])
    if not nodes or not edges:
        return []

    target_id = active_rwy_id.upper()

    adj = {nid: [] for nid in nodes}
    for edge in edges:
        u, v, ref, is_rwy = edge[0], edge[1], edge[2], edge[3]
        is_oneway = edge[4] if len(edge) > 4 else False

        if u in nodes and v in nodes:
            dist = _haversine_m(nodes[u][0], nodes[u][1], nodes[v][0], nodes[v][1])
            if is_rwy and target_id and target_id in ref:
                weight = dist * 5000.0
            elif is_rwy:
                weight = dist * 2.5
            elif not ref:
                weight = dist * 1.3  # Prefer main taxiways over cutting through apron taxilanes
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

    hold_by_node = {}
    for hp in graph.get("holding_points", []):
        nid = hp.get("node_id")
        if nid:
            hold_by_node[nid] = hp

    # Each step tuple: (ref, raw_dist, is_rwy, node_id, is_oneway)
    pq = [(0.0, start_node, [(start_twy, 0.0, False, start_node, False)] if start_twy else [])]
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
                    if hp and target_id in hp.get("runway", "").split("/"):
                        if is_ow and hp.get("ref", "") != ref:
                            continue
                        last_hold_idx = idx
                        last_hold_hp = hp

                if last_hold_idx is not None and last_hold_hp is not None:
                    truncated_steps = steps[: last_hold_idx + 1]
                    hold_ref = last_hold_hp.get("ref", "").upper()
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
                        hp_rwys = hp.get("runway", "").split("/")
                        if target_id and target_id in hp_rwys:
                            continue
                        cross_rwy = hp.get("runway", "")
                        hold_ref = hp.get("ref", "").upper()
                        hold_instruction = (
                            f"HOLD SHORT RWY {cross_rwy} AT {hold_ref}" if hold_ref else f"HOLD SHORT RWY {cross_rwy}"
                        )
                        break

            merged = []
            for ref, d, rwy_flag, _, _ in truncated_steps:
                if not ref:
                    continue
                if merged and merged[-1][0] == ref:
                    merged[-1][1] += d
                else:
                    merged.append([ref, d, rwy_flag])

            if len(merged) > 1 and not merged[0][2] and merged[0][1] < 35.0:
                merged.pop(0)

            clean_route = []
            for ref, total_dist, rwy_flag in merged:
                if rwy_flag and ref.startswith("RWY "):
                    rwy_num = ref.replace("RWY ", "")
                    if target_id and target_id in rwy_num.split("/"):
                        break
                    clean_route.append(f"TAXI RWY {rwy_num}" if total_dist >= 120.0 else f"CROSS RWY {rwy_num}")
                else:
                    clean_route.append(ref)

            # Collapse single-junction bounce artifacts like ['D', 'A3', 'D'] -> ['D']
            deduped = []
            for step in clean_route:
                if len(deduped) >= 2 and deduped[-2] == step and not deduped[-1].startswith(("CROSS ", "TAXI ")):
                    deduped.pop()
                elif not deduped or deduped[-1] != step:
                    deduped.append(step)

            if hold_instruction:
                # If the final taxiway matches the holding point name, merge them instead of repeating it
                if deduped and hold_ref and deduped[-1].upper() == hold_ref:
                    deduped[-1] = hold_instruction
                else:
                    deduped.append(hold_instruction)
            return deduped

        if curr in visited:
            continue
        visited.add(curr)
        for nxt, w, raw_dist, ref, is_rwy, is_oneway in adj[curr]:
            if nxt not in visited:
                next_steps = steps + [(ref, raw_dist, is_rwy, nxt, is_oneway)]
                heapq.heappush(pq, (cost + w, nxt, next_steps))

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


def find_taxi_to_apron(
    icao: str, ac_lat: float, ac_lon: float, pilot_request: str = "", active_rwy_id: str = ""
) -> list[str]:
    graph = get_taxi_graph(icao, ac_lat, ac_lon)
    req = pilot_request.upper()

    # 1. Check if pilot requested a specific Gate or Stand (e.g., "Gate 51", "Stand 22")
    for spot in graph.get("parking", []):
        spot_name = spot.get("name", "").upper()
        if spot_name and spot_name in req:
            return _run_dijkstra(
                graph, ac_lat, ac_lon, spot["lat"], spot["lon"], active_rwy_id=active_rwy_id, is_departure=False
            )

    # 2. Otherwise route to a matching Apron polygon
    aprons = graph.get("aprons", [])
    if not aprons:
        return []

    candidates = [a for a in aprons if _haversine_m(ac_lat, ac_lon, a["lat"], a["lon"]) > 120.0] or aprons

    chosen = None
    for a in candidates:
        if a.get("name") and a["name"].upper() in req:
            chosen = a
            break

    if not chosen:
        if any(k in req for k in ("EAST", "MILITARY", "APRON 2", "APRON TWO", "OLD")):
            chosen = max(candidates, key=lambda a: a["lon"])
        elif any(k in req for k in ("WEST", "MAIN", "TERMINAL")):
            chosen = min(candidates, key=lambda a: a["lon"])
        elif "NORTH" in req:
            chosen = max(candidates, key=lambda a: a["lat"])
        elif "SOUTH" in req:
            chosen = min(candidates, key=lambda a: a["lat"])
        else:
            chosen = min(candidates, key=lambda a: _haversine_m(ac_lat, ac_lon, a["lat"], a["lon"]))

    return _run_dijkstra(
        graph, ac_lat, ac_lon, chosen["lat"], chosen["lon"], active_rwy_id=active_rwy_id, is_departure=False
    )
