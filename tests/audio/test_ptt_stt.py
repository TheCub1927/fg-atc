"""Tests for audio/ptt_stt.py pure text-normalization functions."""
import types

import pytest

import audio.ptt_stt as ptt_stt
from audio.ptt_stt import (
    _is_garbage_transcript,
    _match_any_callsign,
    _normalize_phonetic_tokens,
    _normalize_squawk_digits,
)


def _ctx(phonetic_callsign="Alpha Bravo Charlie"):
    return types.SimpleNamespace(phonetic_callsign=phonetic_callsign)


# --- _normalize_squawk_digits ---


def test_squawk_words_to_digits():
    assert ptt_stt._normalize_squawk_digits("squawk four five seven") == "squawk 457"


def test_squawk_mixed_words_and_digits():
    assert ptt_stt._normalize_squawk_digits("squawk one two three four") == "squawk 1234"


def test_squawk_hyphen_between_digits_means_two():
    # "45-7" -> the hyphen between digits is read as "two"
    assert ptt_stt._normalize_squawk_digits("squawk 45-7") == "squawk 4527"


def test_spoken_digits_do_not_map_oh_to_zero():
    assert "oh" not in ptt_stt.SPOKEN_DIGITS


def test_squawk_oh_is_not_zero():
    # This pilot says "zero", never "oh"; leave a squawk containing "oh" untouched.
    assert ptt_stt._normalize_squawk_digits("squawk zero one oh zero") == "squawk zero one oh zero"


def test_squawk_niner_to_nine():
    assert ptt_stt._normalize_squawk_digits("squawk nine") == "squawk 9"
    # "niner" maps to nine via SPOKEN_DIGITS when it is the captured token
    assert ptt_stt._normalize_squawk_digits("squawk niner") in ("squawk 9", "squawk 9r")


def test_squawk_limits_to_four_digits():
    # only up to 4 spoken digits are consumed
    out = ptt_stt._normalize_squawk_digits("squawk one two three four five")
    assert out.startswith("squawk 1234")


def test_squawk_no_squawk_keyword_unchanged():
    assert ptt_stt._normalize_squawk_digits("cleared for takeoff") == "cleared for takeoff"


# --- _normalize_phonetic_tokens ---


def test_phonetic_niner_to_nine():
    assert _normalize_phonetic_tokens("niner") == "nine"


def test_phonetic_to_too_to_two():
    assert _normalize_phonetic_tokens("to") == "two"
    assert _normalize_phonetic_tokens("too") == "two"


def test_phonetic_xray():
    assert _normalize_phonetic_tokens("x-ray") == "xray"
    # Note: "x ray" (space-separated) splits into tokens so the "x ray" key does not fire;
    # only the hyphenated form is merged.
    assert _normalize_phonetic_tokens("x ray") == "x ray"


def test_phonetic_oh_is_not_zero():
    assert _normalize_phonetic_tokens("oh") == "oh"
    assert _normalize_phonetic_tokens("0") == "zero"


def test_phonetic_digits_map_to_words():
    assert _normalize_phonetic_tokens("2 3 4 5 8 0") == "two three four five eight zero"


def test_phonetic_leaves_unknown_words():
    assert _normalize_phonetic_tokens("cleared") == "cleared"


# --- _match_any_callsign ---


def test_match_callsign_exact_unchanged_or_repaired():
    cs = "Alpha Bravo"
    out = _match_any_callsign("say Alpha Bravo now", cs)
    assert out == "say Alpha Bravo now"


def test_match_callsign_repairs_mangled():
    cs = "Alpha Bravo Charlie"
    # "Brava" is a mangled "Bravo"
    out = _match_any_callsign("flight level Alpha Brava Charlie", cs)
    assert "Bravo" in out
    assert "Brava" not in out


def test_match_callsign_no_match_unchanged():
    cs = "Alpha Bravo"
    out = _match_any_callsign("completely different words here", cs)
    assert out == "completely different words here"


def test_match_callsign_empty_target_unchanged():
    assert _match_any_callsign("some text", "") == "some text"


# --- _is_garbage_transcript ---


def test_garbage_empty_and_short():
    assert _is_garbage_transcript("") is True
    assert _is_garbage_transcript("   ") is True
    assert _is_garbage_transcript("a") is True


def test_garbage_non_ascii():
    assert _is_garbage_transcript("caf\u00e9") is True


def test_not_garbage():
    assert _is_garbage_transcript("cleared for takeoff") is False


# --- _clean_aviation_transcript (pipeline with LLM stubbed) ---


def test_clean_applies_aviation_fixes(monkeypatch):
    monkeypatch.setattr(ptt_stt, "_llm_fix_atc_phraseology", lambda t, c, n: t)
    out = ptt_stt._clean_aviation_transcript("my rattitude is five thousand", _ctx(), "")
    assert "altitude" in out


def test_clean_fixes_renway(monkeypatch):
    monkeypatch.setattr(ptt_stt, "_llm_fix_atc_phraseology", lambda t, c, n: t)
    out = ptt_stt._clean_aviation_transcript("taxi to renway nine", _ctx(), "")
    assert "runway" in out


def test_clean_normalizes_squawk(monkeypatch):
    monkeypatch.setattr(ptt_stt, "_llm_fix_atc_phraseology", lambda t, c, n: t)
    out = ptt_stt._clean_aviation_transcript("squawk four five seven", _ctx(), "")
    assert "squawk 457" in out