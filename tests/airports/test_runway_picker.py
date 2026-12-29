"""Tests for airports.runway_picker (runway selection, phonetic map, runway length)."""
import math

import pytest

from airports.runway_picker import (
    PHONETIC_MAP,
    _runway_length_ft,
    _speak_tokens,
    format_taxiway_phonetic,
    pick_active_runway,
)


# --- _runway_length_ft ---


def test_runway_length_ft_prefers_length_ft():
    rwy = {"length_ft": 3000}
    assert _runway_length_ft(rwy) == 3000.0


def test_runway_length_ft_converts_metres():
    rwy = {"length_m": 1000}
    assert _runway_length_ft(rwy) == pytest.approx(1000 * 3.28084)


def test_runway_length_ft_from_thresholds():
    rwy = {"lat": 0.0, "lon": 0.0, "end_lat": 0.01, "end_lon": 0.0}
    # 0.01 degree lat = 0.01 * 60 nm * 6076.12 ft
    expected = 0.01 * 60.0 * 6076.12
    assert _runway_length_ft(rwy) == pytest.approx(expected, rel=1e-6)


def test_runway_length_ft_missing_returns_zero():
    assert _runway_length_ft({}) == 0.0
    assert _runway_length_ft({"id": "17"}) == 0.0


# --- _is_helipad (via pick_active_runway filtering) ---


def test_helipad_detected_by_id_prefix():
    rwy = {"id": "H1", "heading": 0.0, "length_ft": 100}
    # pick_active_runway with only helipads and a fixed-wing should fall back to all
    result = pick_active_runway([rwy], 0, 0, is_helicopter=False)
    assert result["id"] == "H1"


def test_helipad_detected_by_flag():
    rwy = {"id": "09", "heading": 90.0, "length_ft": 100, "is_helipad": True}
    result = pick_active_runway([rwy], 0, 0, is_helicopter=False)
    # Only helipad available, so it's chosen despite being a helipad
    assert result["id"] == "09"


# --- pick_active_runway ---


def test_pick_active_runway_empty_returns_default():
    result = pick_active_runway([], 0, 0)
    assert result["id"] == "active"
    assert result["heading"] == 0.0


def test_pick_active_runway_headwind_prefers_headwind():
    # Two identical-length runways; pick the one with more headwind
    runways = [
        {"id": "09", "heading": 90.0, "length_ft": 5000},
        {"id": "27", "heading": 270.0, "length_ft": 5000},
    ]
    # Wind from 270 (heading 270 runway is into the wind)
    result = pick_active_runway(runways, 270, 20)
    assert result["id"] == "27"


def test_pick_active_runway_calm_prefers_longest():
    runways = [
        {"id": "09", "heading": 90.0, "length_ft": 3000},
        {"id": "27", "heading": 270.0, "length_ft": 6000},
    ]
    result = pick_active_runway(runways, 0, 0)  # calm
    assert result["id"] == "27"


def test_pick_active_runway_helipads_excluded_for_fixed_wing():
    runways = [
        {"id": "H1", "heading": 0.0, "length_ft": 10000},  # long helipad
        {"id": "09", "heading": 90.0, "length_ft": 5000},
    ]
    result = pick_active_runway(runways, 0, 0, is_helicopter=False)
    assert result["id"] == "09"


def test_pick_active_runway_helipads_preferred_for_helicopter():
    runways = [
        {"id": "09", "heading": 90.0, "length_ft": 5000},
        {"id": "H1", "heading": 0.0, "length_ft": 10000},
    ]
    result = pick_active_runway(runways, 0, 0, is_helicopter=True)
    assert result["id"] == "H1"


def test_pick_active_runway_falls_back_to_all_if_no_fixed_wing():
    runways = [{"id": "H1", "heading": 0.0, "length_ft": 1000}]
    result = pick_active_runway(runways, 0, 0, is_helicopter=False)
    assert result["id"] == "H1"


def test_pick_active_runway_wind_calm_threshold():
    # At exactly 5 kt, the >=5 branch (headwind) kicks in
    runways = [
        {"id": "09", "heading": 90.0, "length_ft": 3000},
        {"id": "27", "heading": 270.0, "length_ft": 6000},
    ]
    # Wind 090 at 5 kt: runway 09 has strong headwind but shorter; should win by headwind
    result = pick_active_runway(runways, 90, 5)
    assert result["id"] == "09"


# --- format_taxiway_phonetic ---


def test_format_taxiway_phonetic_taxi_rwy():
    # "/" is replaced with a space, not "slash"
    assert format_taxiway_phonetic("TAXI RWY 17/35") == "via Runway One Seven Three Five"


def test_format_taxiway_phonetic_cross_rwy():
    assert format_taxiway_phonetic("CROSS RWY 12/30") == "cross Runway One Two Three Zero"


def test_format_taxiway_phonetic_rwy():
    assert format_taxiway_phonetic("RWY 27") == "Runway Two Seven"


def test_format_taxiway_phonetic_plain_taxiway():
    assert format_taxiway_phonetic("J3") == "Juliett Three"


def test_format_taxiway_phonetic_strips_parentheticals():
    assert format_taxiway_phonetic("A3 (via B4)") == "Alpha Three"


def test_format_taxiway_phonetic_empty():
    assert format_taxiway_phonetic("") == ""


def test_speak_tokens_digits():
    assert _speak_tokens("0123456789") == "Zero One Two Three Four Five Six Seven Eight Niner"


def test_phonetic_map_complete():
    for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789":
        assert ch in PHONETIC_MAP
