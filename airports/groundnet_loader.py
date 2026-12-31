import json
import math
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from config import cfg


def find_fg_groundnet(icao: str) -> Path | None:
    """Searches configured FlightGear scenery / TerraSync directories for <ICAO>.groundnet.xml."""
    icao = (icao or "").upper().strip()
    if len(icao) != 4:
        return None

    rel_subpath = Path("Airports") / icao[0] / icao[1] / icao[2] / f"{icao}.groundnet.xml"
    usual = ["~/.fgfs/TerraSync", "~/.fgfs/Scenery",
             "~/.var/app/org.flightgear.FlightGear/.fgfs/TerraSync"]
    for root_str in list(getattr(cfg.flightgear, "scenery_paths", [])) + usual:
        candidate = Path(root_str).expanduser() / rel_subpath
        if candidate.is_file():
            return candidate
    return None


def load_groundnet_graph(filepath: Path) -> dict:
    """Parses FlightGear's native <ICAO>.groundnet.xml into the exact graph dict format used by taxi_router."""
    tree = ET.parse(filepath)
    root = tree.getroot()

    graph: dict[str, Any] = {"nodes": {}, "edges": [], "aprons": [], "parking": [], "holding_points": []}

    # 1. Parking stands (includes exact heading!)
    parking_list = root.find("parkingList")
    if parking_list is not None:
        for p in parking_list.findall("Parking"):
            idx = p.attrib.get("index", "")
            lat = _parse_fg_coord(p.attrib.get("lat", ""))
            lon = _parse_fg_coord(p.attrib.get("lon", ""))
            hdg = float(p.attrib.get("heading", 0.0))
            name = (p.attrib.get("name") or "").strip()
            number = (p.attrib.get("number") or "").strip()
            full_name = f"{name} {number}".strip() or f"Stand {idx}"
            if lat is not None and lon is not None:
                graph["nodes"][idx] = [lat, lon]
                graph["parking"].append({
                    "name": full_name,
                    "apron": name,
                    "lat": lat,
                    "lon": lon,
                    "heading": hdg,
                    "node_id": idx,
                })

    # 2. Taxiway nodes
    taxi_nodes = root.find("TaxiNodes")
    if taxi_nodes is not None:
        for n in taxi_nodes.findall("node"):
            idx = n.attrib.get("index", "")
            lat = _parse_fg_coord(n.attrib.get("lat", ""))
            lon = _parse_fg_coord(n.attrib.get("lon", ""))
            is_on_rwy = n.attrib.get("isOnRunway") == "1"
            if lat is not None and lon is not None:
                graph["nodes"][idx] = [lat, lon]
                if is_on_rwy:
                    graph.setdefault("runway_nodes", set()).add(idx)
    # 3. Directed taxiway arcs (segments)
    taxi_segs = root.find("TaxiWaySegments")
    if taxi_segs is not None:
        for seg in taxi_segs.findall("arc"):
            u = seg.attrib.get("begin", "")
            v = seg.attrib.get("end", "")
            name = (seg.attrib.get("name") or "").strip().upper()
            if u in graph["nodes"] and v in graph["nodes"]:
                # Treat FlightGear groundnet arcs as bidirectional so arrivals can taxi back to gates
                on_rwy = {u, v} <= graph.get("runway_nodes", set())
                graph["edges"].append([u, v, name, on_rwy, False])

    icao = Path(filepath).name.split(".")[0].upper()
    _mark_runway_holds(graph, icao, graph.pop("runway_nodes", set()))
    _use_chart_names(graph, icao)
    return graph


def _chart_features(icao: str) -> list[dict]:
    path = Path(cfg.cache_dir) / "airports" / f"{icao}.geojson"
    if not path.is_file():
        return []
    try:
        return json.loads(path.read_text(encoding="utf-8"))["features"]
    except Exception as e:
        print(f"[Chart Error]: {path}: {e}")
        return []


def _metres(lat: float, lon: float, origin: tuple[float, float]) -> tuple[float, float]:
    """(east, north) of a point from origin (lat, lon)."""
    return ((lon - origin[1]) * 111_320.0 * math.cos(math.radians(origin[0])), (lat - origin[0]) * 111_320.0)


def _off_line(point: list[float], line: list[list[float]]) -> float:
    """Metres from a [lat, lon] point to a GeoJSON line of [lon, lat] pairs."""
    pts = [_metres(c[1], c[0], (point[0], point[1])) for c in line]
    best = math.inf
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        dx, dy = bx - ax, by - ay
        f = max(0.0, min(1.0, -(ax * dx + ay * dy) / (dx * dx + dy * dy or 1.0)))
        best = min(best, math.hypot(ax + f * dx, ay + f * dy))
    return best


def _runway_lines(icao: str, features: list[dict]) -> list[tuple[str, list]]:
    """(name such as '17/35', [[lon, lat], [lon, lat]]) from FlightGear's runway data, else the chart."""
    lines = []
    try:
        from airports.database import get_airport_info
        for r in get_airport_info(icao).get("runways", []):
            if "lat" not in r or not r.get("length_m"):
                continue
            ident = str(r["id"]).upper()
            number, side = int(ident[:2]), ident[2:]
            other = f"{(number + 17) % 36 + 1:02d}" + {"L": "R", "R": "L"}.get(side, side)
            hdg = math.radians(float(r["heading"]))
            north = r["length_m"] * math.cos(hdg) / 111_320.0
            east = r["length_m"] * math.sin(hdg) / (111_320.0 * math.cos(math.radians(r["lat"])))
            lines.append(("/".join(sorted((ident, other))),
                          [[r["lon"], r["lat"]], [r["lon"] + east, r["lat"] + north]]))
    except Exception as e:
        print(f"[Runway Data Error]: {icao}: {e}")
    return lines or [(f["properties"]["ref"], f["geometry"]["coordinates"]) for f in features
                     if f.get("properties", {}).get("aeroway") == "runway" and f["properties"].get("ref")
                     and f["geometry"]["type"] == "LineString"]


def _mark_runway_holds(graph: dict, icao: str, runway_nodes: set) -> None:
    """Scenery files rarely mark holding points, so take the last node before each runway node.
    The holding point's own name comes from the hand-mapped chart, where there is one."""
    features = _chart_features(icao)
    runways = _runway_lines(icao, features)
    named = [(f["properties"]["ref"], f["geometry"]["coordinates"]) for f in features
             if f.get("properties", {}).get("aeroway") == "holding_position" and f["properties"].get("ref")
             and f["geometry"]["type"] == "Point"]
    if not runways:
        return                                      # nothing to call them: say nothing
    holds = {}
    for u, v, *_ in graph["edges"]:
        for off, on in ((u, v), (v, u)):
            if on in runway_nodes and off not in runway_nodes:
                holds[off] = min(runways, key=lambda r: _off_line(graph["nodes"][on], r[1]))[0]
    for idx, runway in holds.items():
        lat, lon = graph["nodes"][idx]
        near = [(math.hypot(*_metres(c[1], c[0], (lat, lon))), ref) for ref, c in named]
        distance, ref = min(near, default=(math.inf, ""))
        graph["holding_points"].append({"ref": ref if distance <= 60.0 else "", "runway": runway,
                                        "lat": lat, "lon": lon, "node_id": idx, "is_runway": False})


def _use_chart_names(graph: dict, icao: str, within_m: float = 40.0) -> None:
    """Gives each scenery stand the name and apron of the hand-mapped stand at the same spot."""
    features = _chart_features(icao)
    pairs = []
    for c, f in enumerate(features):
        props = f.get("properties", {})
        if props.get("aeroway") != "parking_position" or f["geometry"]["type"] != "Point" or not props.get("ref"):
            continue
        lon, lat = f["geometry"]["coordinates"][:2]
        for i, s in enumerate(graph["parking"]):
            d = math.hypot(s["lat"] - lat, (s["lon"] - lon) * math.cos(math.radians(lat))) * 111_320.0
            if d <= within_m:
                pairs.append((d, i, c, props))
    stands, charted = set(), set()
    for _, i, c, props in sorted(pairs, key=lambda p: p[:3]):    # closest pairs first, each used once
        if i not in stands and c not in charted:
            stands.add(i)
            charted.add(c)
            graph["parking"][i]["name"] = str(props["ref"])
            graph["parking"][i]["apron"] = str(props.get("apron") or graph["parking"][i]["apron"])


def _parse_fg_coord(raw: str) -> float | None:
    """Parses decimal degrees or FlightGear N00 02.543 / E032 26.612 format."""
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        pass

    hemi = raw[0].upper()
    if hemi not in ("N", "S", "E", "W"):
        return None
    parts = raw[1:].strip().split()
    if len(parts) != 2:
        return None
    deg = float(parts[0])
    mins = float(parts[1])
    val = deg + (mins / 60.0)
    return -val if hemi in ("S", "W") else val
