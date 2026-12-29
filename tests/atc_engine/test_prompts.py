"""Tests for atc_engine.prompts formatting helpers and prompt construction."""
import pytest

# prompts.py imports flightgear.models.AircraftContext and config.cfg at module level.
# conftest.cfg provides a deterministic config; flightgear.models is the real module
# (AircraftContext is a real dataclass), so we import normally.
from atc_engine.prompts import (
    _extract_crossing_runway,
    _format_route_phrase,
    _spoken_freq,
    _spoken_runway,
    _spoken_taxiway,
    prompt_air,
    prompt_ground,
)


# --- _spoken_freq ---


def test_spoken_freq_simple():
    # The phonetic map spells "." as "decimal" and 9 as "niner"
    assert _spoken_freq(121.9) == "one two one decimal niner"


def test_spoken_freq_none_empty():
    assert _spoken_freq(None) == ""
    assert _spoken_freq("") == ""
    assert _spoken_freq(0) == ""


def test_spoken_freq_integer_gets_decimal():
    # 118 -> "118.0" -> "one one eight decimal zero"
    assert _spoken_freq(118) == "one one eight decimal zero"


# --- _spoken_runway ---


def test_spoken_runway_single():
    assert _spoken_runway("17") == "one seven"


def test_spoken_runway_dual():
    assert _spoken_runway("12/30") == "one two slash three zero"


def test_spoken_runway_letters():
    # L/R/C suffixes
    assert "left" in _spoken_runway("17L")
    assert "right" in _spoken_runway("17R")
    assert "center" in _spoken_runway("17C")


def test_spoken_runway_empty_fallback():
    assert _spoken_runway("") == ""


# --- _spoken_taxiway ---


def test_spoken_taxiway_letters_digits():
    assert _spoken_taxiway("J3") == "Juliett three"
    assert _spoken_taxiway("A4") == "Alpha four"
    assert _spoken_taxiway("TT") == "Tango Tango"


def test_spoken_taxiway_empty_fallback():
    assert _spoken_taxiway("") == ""


# --- _extract_crossing_runway ---


def test_extract_crossing_from_hold_short():
    steps = ["A3", "HOLD SHORT RWY 12/30 AT A3"]
    assert _extract_crossing_runway(steps, "17") == "12/30"


def test_extract_crossing_from_cross_rwy():
    steps = ["A3", "CROSS RWY 12/30", "D"]
    assert _extract_crossing_runway(steps, "17") == "12/30"


def test_extract_crossing_ignores_active_runway():
    steps = ["HOLD SHORT RWY 17 AT A3"]
    assert _extract_crossing_runway(steps, "17") == ""


def test_extract_crossing_empty():
    assert _extract_crossing_runway([], "17") == ""


# --- _format_route_phrase ---


def test_format_route_phrase_single_taxiway():
    result = _format_route_phrase(["D"])
    assert "Delta" in result


def test_format_route_phrase_hold_short_with_taxiway():
    result = _format_route_phrase(["D", "HOLD SHORT RWY 17 AT A4"])
    assert "hold short of Runway one seven" in result
    assert "Alpha four" in result


def test_format_route_phrase_dual_runway_hold():
    result = _format_route_phrase(["A3", "HOLD SHORT RWY 12/30 AT A3"])
    assert "one two slash three zero" in result


def test_format_route_phrase_cross_rwy():
    result = _format_route_phrase(["A3", "CROSS RWY 12/30", "D"])
    assert "cross Runway one two slash three zero" in result
    assert "Delta" in result


def test_format_route_phrase_taxi_rwy_backtrack():
    result = _format_route_phrase(["TAXI RWY 17"])
    assert "backtrack Runway one seven" in result


def test_format_route_phrase_empty():
    assert _format_route_phrase([]) == ""


def test_format_route_phrase_two_items_comma():
    result = _format_route_phrase(["A", "B"])
    assert ", and" in result


# --- prompt_ground / prompt_air (structure & key rules) ---


def test_prompt_ground_uncontrolled_unicom(make_ctx, make_state):
    ctx = make_ctx(is_towered=False)
    state = make_state()
    prompt = prompt_ground(
        ctx=ctx,
        state=state,
        pending_squawk="4512",
        spoken_squawk="four five one two",
        taxi_out=[],
        taxi_in=[],
    )
    assert "Unicom" in prompt
    assert "UNCONTROLLED" in prompt


def test_prompt_ground_contain_active_runway(make_ctx, make_state):
    ctx = make_ctx()
    state = make_state(active_rwy="17")
    prompt = prompt_ground(
        ctx=ctx,
        state=state,
        pending_squawk="4512",
        spoken_squawk="four five one two",
        taxi_out=[],
        taxi_in=[],
    )
    assert "Runway one seven" in prompt
    assert "GROQ" not in prompt  # no accidental placeholders


def test_prompt_ground_json_schema_fields(make_ctx, make_state):
    ctx = make_ctx()
    state = make_state()
    prompt = prompt_ground(
        ctx=ctx,
        state=state,
        pending_squawk="4512",
        spoken_squawk="four five one two",
        taxi_out=[],
        taxi_in=[],
    )
    # The prompt must instruct the LLM to reply with the JSON schema
    assert '"intent"' in prompt
    assert '"assigned_squawk"' in prompt
    assert '"atc_speech"' in prompt
    assert '"new_runway"' in prompt


def test_prompt_air_contains_sector(make_ctx, make_state):
    ctx = make_ctx(on_ground=False)
    state = make_state()
    prompt = prompt_air(
        ctx=ctx,
        state=state,
        sector="north",
        is_aligned=False,
        circuit_leg="DOWNWIND",
    )
    assert "north" in prompt
    assert "DOWNWIND" in prompt or "downwind" in prompt.lower()


def test_prompt_air_json_schema_fields(make_ctx, make_state):
    ctx = make_ctx(on_ground=False)
    state = make_state()
    prompt = prompt_air(
        ctx=ctx,
        state=state,
        sector="east",
        is_aligned=True,
        circuit_leg="FINAL",
    )
    assert '"intent"' in prompt
    assert '"landing_cleared"' in prompt
    assert '"pattern_dir"' in prompt


def test_callsign_check_rule_included_when_unidentified(make_ctx, make_state):
    ctx = make_ctx()
    state = make_state(identified=False)
    prompt = prompt_ground(
        ctx=ctx,
        state=state,
        pending_squawk="4512",
        spoken_squawk="four five one two",
        taxi_out=[],
        taxi_in=[],
    )
    assert "FIRST CONTACT RULE" in prompt
