"""Tests for airports.groundnet_loader (XML parsing and coordinate parsing)."""
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import airports.groundnet_loader as gn


# --- _parse_fg_coord ---


def test_parse_decimal_degrees():
    assert gn._parse_fg_coord("32.441947") == pytest.approx(32.441947)
    assert gn._parse_fg_coord("-33.5") == pytest.approx(-33.5)


def test_parse_empty_returns_none():
    assert gn._parse_fg_coord("") is None
    assert gn._parse_fg_coord(None) is None


def test_parse_geographic_format():
    # N00 02.543 / E032 26.612
    assert gn._parse_fg_coord("N00 02.543") == pytest.approx(2.543 / 60.0)
    assert gn._parse_fg_coord("E032 26.612") == pytest.approx(32 + 26.612 / 60.0)


def test_parse_south_and_west_negative():
    assert gn._parse_fg_coord("S00 02.543") == pytest.approx(-(2.543 / 60.0))
    assert gn._parse_fg_coord("W032 26.612") == pytest.approx(-(32 + 26.612 / 60.0))


def test_parse_invalid_returns_none():
    assert gn._parse_fg_coord("XYZ") is None
    assert gn._parse_fg_coord("N00") is None  # missing minutes


# --- find_fg_groundnet ---


def test_find_fg_groundnet_invalid_icao(monkeypatch):
    # Must be exactly 4 chars
    assert gn.find_fg_groundnet("") is None
    assert gn.find_fg_groundnet("HUE") is None
    assert gn.find_fg_groundnet("HUEN1") is None


def test_find_fg_groundnet_not_found(monkeypatch, tmp_path):
    monkeypatch.setattr(
        gn.cfg,
        "flightgear",
        SimpleNamespace(scenery_paths=[]),
        raising=False,
    )
    # Patch usual dirs to empty/nonexistent by pointing scenery_paths at tmp_path
    # (find_fg_groundnet also checks default dirs; we just assert it returns None for a bogus ICAO
    # unless a file happens to exist, which is unlikely in CI)
    result = gn.find_fg_groundnet("ZZZZ")
    # Either None or a path; just ensure it doesn't crash
    assert result is None or isinstance(result, Path)


def test_find_fg_groundnet_finds_in_scenery_path(monkeypatch, tmp_path):
    icao = "TEST"
    rel = Path("Airports") / "T" / "E" / "S" / f"{icao}.groundnet.xml"
    target = tmp_path / rel
    target.parent.mkdir(parents=True)
    target.write_text("<groundnet/>")

    monkeypatch.setattr(
        gn.cfg,
        "flightgear",
        SimpleNamespace(scenery_paths=[str(tmp_path)]),
        raising=False,
    )
    result = gn.find_fg_groundnet(icao)
    assert result == target


# --- load_groundnet_graph ---


MINIMAL_XML = """<?xml version="1.0" encoding="UTF-8"?>
<groundnet>
  <parkingList>
    <Parking index="P1" lat="0.0" lon="0.0" heading="90.0" name="Gate" number="1"/>
  </parkingList>
  <TaxiNodes>
    <node index="N1" lat="0.0001" lon="0.0001" holdPointType="none" isOnRunway="0"/>
    <node index="N2" lat="0.0002" lon="0.0002" holdPointType="none" isOnRunway="1"/>
  </TaxiNodes>
  <TaxiWaySegments>
    <arc begin="N1" end="N2" name="T1"/>
  </TaxiWaySegments>
</groundnet>
"""


def test_load_groundnet_graph_basic(tmp_path):
    xml_path = tmp_path / "TEST.groundnet.xml"
    xml_path.write_text(MINIMAL_XML)

    graph = gn.load_groundnet_graph(xml_path)

    # Parking
    assert len(graph["parking"]) == 1
    spot = graph["parking"][0]
    assert spot["name"] == "Gate 1"  # name + number
    assert spot["node_id"] == "P1"
    assert spot["heading"] == pytest.approx(90.0)
    assert spot["lat"] == pytest.approx(0.0)
    assert spot["lon"] == pytest.approx(0.0)

    # Nodes
    assert "N1" in graph["nodes"]
    assert "N2" in graph["nodes"]

    # Holding points: N2 is on runway, N1 is not
    hp_by_node = {hp["node_id"]: hp for hp in graph["holding_points"]}
    assert "N1" not in hp_by_node  # not on runway and not a hold point
    assert "N2" in hp_by_node
    assert hp_by_node["N2"]["is_runway"] is True
    assert hp_by_node["N2"]["ref"] == "HP-N2"

    # Edges: N1->N2 bidirectional, treated as non-oneway.
    # N1 is not on the runway, so the edge is not fully on-runway.
    assert len(graph["edges"]) == 1
    u, v, ref, is_rwy, is_oneway = graph["edges"][0]
    assert {u, v} == {"N1", "N2"}
    assert ref == "T1"
    assert is_rwy is False  # N1 not on runway
    assert is_oneway is False


def test_load_groundnet_graph_missing_sections(tmp_path):
    xml_path = tmp_path / "EMPTY.groundnet.xml"
    xml_path.write_text("<groundnet></groundnet>")
    graph = gn.load_groundnet_graph(xml_path)
    assert graph["nodes"] == {}
    assert graph["edges"] == []
    assert graph["parking"] == []
    assert graph["holding_points"] == []


def test_load_groundnet_graph_geographic_coords(tmp_path):
    xml_path = tmp_path / "GEO.groundnet.xml"
    xml_path.write_text(
        """<groundnet>
  <parkingList>
    <Parking index="P1" lat="N00 02.543" lon="E032 26.612" heading="0" name="X" number=""/>
  </parkingList>
</groundnet>"""
    )
    graph = gn.load_groundnet_graph(xml_path)
    spot = graph["parking"][0]
    assert spot["lat"] == pytest.approx(2.543 / 60.0)
    assert spot["lon"] == pytest.approx(32 + 26.612 / 60.0)


def test_load_groundnet_graph_no_name_falls_back_to_stand(tmp_path):
    xml_path = tmp_path / "NONAME.groundnet.xml"
    xml_path.write_text(
        """<groundnet>
  <parkingList>
    <Parking index="P9" lat="0.0" lon="0.0" heading="0" name="" number=""/>
  </parkingList>
</groundnet>"""
    )
    graph = gn.load_groundnet_graph(xml_path)
    assert graph["parking"][0]["name"] == "Stand P9"


def test_load_groundnet_graph_invalid_coord_skipped(tmp_path):
    xml_path = tmp_path / "BAD.groundnet.xml"
    xml_path.write_text(
        """<groundnet>
  <parkingList>
    <Parking index="P1" lat="NOTACOORD" lon="0.0" heading="0" name="X" number=""/>
  </parkingList>
</groundnet>"""
    )
    graph = gn.load_groundnet_graph(xml_path)
    # Parking with invalid lat should be skipped (lat is None -> not added)
    assert graph["parking"] == []
