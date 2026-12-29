import os
from pathlib import Path
import xml.etree.ElementTree as ET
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

    graph = {"nodes": {}, "edges": [], "aprons": [], "parking": [], "holding_points": []}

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

    # 2. Taxiway nodes & hold-short points
    taxi_nodes = root.find("TaxiNodes")
    if taxi_nodes is not None:
        for n in taxi_nodes.findall("node"):
            idx = n.attrib.get("index", "")
            lat = _parse_fg_coord(n.attrib.get("lat", ""))
            lon = _parse_fg_coord(n.attrib.get("lon", ""))
            hold_type = (n.attrib.get("holdPointType") or "none").lower()
            is_on_rwy = n.attrib.get("isOnRunway") == "1"
            if lat is not None and lon is not None:
                graph["nodes"][idx] = [lat, lon]
                if is_on_rwy:
                    graph.setdefault("runway_nodes", set()).add(idx)
                if hold_type != "none" or is_on_rwy:
                    graph["holding_points"].append({
                        "ref": f"HP-{idx}",
                        "runway": "",
                        "lat": lat,
                        "lon": lon,
                        "node_id": idx,
                        "is_runway": is_on_rwy,
                    })

    # 3. Directed taxiway arcs (segments)
    taxi_segs = root.find("TaxiWaySegments")
    if taxi_segs is not None:
        for seg in taxi_segs.findall("arc"):
            u = seg.attrib.get("begin", "")
            v = seg.attrib.get("end", "")
            name = (seg.attrib.get("name") or "").strip().upper()
            is_pushback = seg.attrib.get("isPushBackRoute") == "1"
            if u in graph["nodes"] and v in graph["nodes"]:
                # Treat FlightGear groundnet arcs as bidirectional so arrivals can taxi back to gates
                on_rwy = {u, v} <= graph.get("runway_nodes", set())
                graph["edges"].append([u, v, name, on_rwy, False])

    graph.pop("runway_nodes", None)
    return graph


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
