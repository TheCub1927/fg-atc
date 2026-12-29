"""Tests for atc_engine/brain.py pure helpers."""
import types

import pytest

from atc_engine.brain import (
    _check_readback_in_python,
    _get_approach_geometry,
    _infer_pattern_dir,
    _parse_ai_response,
)
from flightgear.models import AircraftContext, SimTelemetry


def ctx_with(lat=0.0, lon=0.0, heading=0.0, on_ground=True, **sim_kw):
    sim = SimTelemetry(lat=lat, lon=lon, heading=heading, on_ground=on_ground, **sim_kw)
    return AircraftContext(
        sim=sim,
        phonetic_callsign="TEST",
        airport_icao="KJFK",
        airport_name="Test",
        is_towered=True,
    )


def fake_state(assigned=None):
    return types.SimpleNamespace(assigned=assigned or {})


# --- _parse_ai_response ---


def test_parse_ai_response_clean_json():
    raw = '{"intent": "CLEARED_TO land", "atc_speech": "cleared for takeoff"}'
    out = _parse_ai_response(raw, "ABC123")
    assert out["intent"] == "CLEARED_TO land"
    assert out["atc_speech"] == "cleared for takeoff"


def test_parse_ai_response_code_fence():
    raw = '```json\n{"intent": "X", "atc_speech": "hi"}\n```'
    out = _parse_ai_response(raw, "ABC123")
    assert out["intent"] == "X"
    assert out["atc_speech"] == "hi"


def test_parse_ai_response_trailing_text():
    raw = 'Here is the result: {"intent": "Y", "atc_speech": "hello"} hope that helps'
    out = _parse_ai_response(raw, "ABC123")
    assert out["intent"] == "Y"
    assert out["atc_speech"] == "hello"


def test_parse_ai_response_truncated_speech_regex():
    # truncated mid-string: regex fallback should still capture atc_speech
    raw = '{"intent": "Z", "atc_speech": "cleared for takeoff and'
    out = _parse_ai_response(raw, "ABC123")
    assert "takeoff" in out["atc_speech"]


def test_parse_ai_response_no_json_uses_fallback():
    out = _parse_ai_response("garbage no json here", "ABC123")
    assert out["intent"] == "INFO_OR_CHANGE"
    assert "ABC123" in out["atc_speech"]
    assert "say again" in out["atc_speech"]


def test_parse_ai_response_valid_json_wins_even_empty_speech():
    # Valid JSON is returned as-is (step 2), even if atc_speech is empty.
    out = _parse_ai_response('{"intent": "X", "atc_speech": ""}', "ABC123")
    assert out == {"intent": "X", "atc_speech": ""}


# --- _check_readback_in_python ---


def test_readback_ok_when_squawk_and_alt_present():
    state = fake_state({"squawk": "1234", "altitude": "5000"})
    # digits spelled individually (the converter doesn't expand "thousand")
    assert _check_readback_in_python("squawk one two three four altitude five zero zero zero", state) is True


def test_readback_ok_with_number_words():
    state = fake_state({"squawk": "1200", "altitude": "3500"})
    assert _check_readback_in_python("squawk one two zero zero altitude three five zero zero", state) is True


def test_readback_ok_when_no_requirements():
    # nothing assigned -> trivially ok
    assert _check_readback_in_python("any transcript", fake_state({})) is True


def test_readback_missing_squawk():
    state = fake_state({"squawk": "1234", "altitude": "5000"})
    assert _check_readback_in_python("altitude five thousand", state) is False


def test_readback_missing_altitude():
    state = fake_state({"squawk": "1234", "altitude": "5000"})
    assert _check_readback_in_python("squawk one two three four", state) is False


def test_readback_wrong_squawk():
    state = fake_state({"squawk": "1234", "altitude": "5000"})
    assert _check_readback_in_python("squawk nine nine nine nine altitude five thousand", state) is False


# --- _get_approach_geometry ---


def test_approach_geometry_empty_rwy():
    ctx = ctx_with()
    sector, aligned = _get_approach_geometry(ctx, {})
    assert sector == "inbound"
    assert aligned is False


def test_approach_geometry_sector_and_alignment():
    # Runway heading 0 (north), plane directly south of it heading north -> aligned, from "south"
    rwy = {"lat": 0.0, "lon": 0.0, "heading": 0.0}
    # plane south of airport (lat negative), heading north (0)
    ctx = ctx_with(lat=-0.1, lon=0.0, heading=0.0)
    sector, aligned = _get_approach_geometry(ctx, rwy)
    assert sector == "south"
    assert aligned is True


def test_approach_geometry_not_aligned():
    rwy = {"lat": 0.0, "lon": 0.0, "heading": 0.0}
    ctx = ctx_with(lat=-0.1, lon=0.0, heading=90.0)  # heading east while rwy north
    sector, aligned = _get_approach_geometry(ctx, rwy)
    assert aligned is False


def test_approach_geometry_sector_east():
    # plane east of airport, heading west (270) toward runway heading 270
    rwy = {"lat": 0.0, "lon": 0.0, "heading": 270.0}
    ctx = ctx_with(lat=0.0, lon=0.1, heading=270.0)
    sector, aligned = _get_approach_geometry(ctx, rwy)
    assert sector == "east"
    assert aligned is True


# --- _infer_pattern_dir ---


def test_infer_pattern_dir_explicit():
    ctx = ctx_with()
    assert _infer_pattern_dir(ctx, {"id": "09", "pattern_dir": "right"}) == "right"
    assert _infer_pattern_dir(ctx, {"id": "09", "pattern_dir": "left"}) == "left"


def test_infer_pattern_dir_from_suffix():
    ctx = ctx_with()
    assert _infer_pattern_dir(ctx, {"id": "09R"}) == "right"
    assert _infer_pattern_dir(ctx, {"id": "09L"}) == "left"


def test_infer_pattern_dir_default_left():
    ctx = ctx_with()
    assert _infer_pattern_dir(ctx, {"id": "09"}) == "left"
    assert _infer_pattern_dir(ctx, None) == "left"


def test_infer_pattern_dir_on_ground_right_when_behind():
    # plane on ground to the southwest (behind-right of an east-heading runway)
    # runway heading 90 (east); plane southwest gives rel_angle in the "right" wedge
    rwy = {"id": "09", "lat": 0.0, "lon": 0.0, "heading": 90.0}
    ctx = ctx_with(lat=-0.05, lon=-0.08, heading=90.0, on_ground=True)
    assert _infer_pattern_dir(ctx, rwy) == "right"