"""Tests for audio/tts.py _split_sentences (pure)."""
import audio.tts as tts


def test_split_single_sentence():
    assert tts._split_sentences("hello world") == ["hello world"]


def test_split_multiple_sentences():
    assert tts._split_sentences("First one. Second two! Third three?") == [
        "First one.", "Second two!", "Third three?",
    ]


def test_split_strips_whitespace():
    assert tts._split_sentences("  A.   B.  ") == ["A.", "B."]


def test_split_empty_returns_single():
    assert tts._split_sentences("") == [""]
    assert tts._split_sentences("   ") == [""]