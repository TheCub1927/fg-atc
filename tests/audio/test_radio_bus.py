"""Tests for audio/radio_bus.py (FrequencyBus tuning/playback logic)."""
import asyncio

import numpy as np
import pytest

from audio import radio_bus
from audio.radio_bus import FrequencyBus, LiveTransmission


def _bus(monkeypatch, speech_words_per_sec=2.0, min_join=0.6, tolerance=0.05, mic_pause=0.0, duration=0.3):
    monkeypatch.setattr(radio_bus, "cfg", type("C", (), {
        "traffic": type("T", (), {"speech_words_per_sec": speech_words_per_sec,
                                   "min_join_remaining_sec": min_join,
                                   "mic_release_pause_sec": mic_pause})(),
        "flightgear": type("F", (), {"freq_tolerance": tolerance})(),
    })())
    # Shorten the broadcast wait for behavioral tests (the real formula is covered
    # separately in test_estimate_duration_respects_minimum).
    monkeypatch.setattr(FrequencyBus, "estimate_duration", lambda self, text: duration)

    async def fake_synthesize(text, voice, distance_nm=0.0):
        return np.zeros(int(duration * radio_bus.RATE), dtype=np.int16)

    monkeypatch.setattr(radio_bus, "synthesize", fake_synthesize)
    played, stopped = [], []

    async def play_clip_fn(text, voice, start_sec=0, show_subtitle=False, distance_nm=0.0):
        played.append((text, voice, start_sec, show_subtitle))

    async def stop_clip_fn():
        stopped.append(True)

    bus = FrequencyBus(play_clip_fn=play_clip_fn, stop_clip_fn=stop_clip_fn)
    return bus, played, stopped


# --- pure helpers ---


def test_key_formats_three_decimals():
    b = FrequencyBus(play_clip_fn=lambda *a, **k: None, stop_clip_fn=lambda: None)
    assert b._key(121.9) == "121.900"
    assert b._key(121.9) == b._key(121.9001)
    assert b._key(121.9) != b._key(121.901)


def test_get_lock_stable_per_key():
    b = FrequencyBus(play_clip_fn=lambda *a, **k: None, stop_clip_fn=lambda: None)
    assert b._get_lock(121.9) is b._get_lock(121.900)
    assert b._get_lock(121.9) is not b._get_lock(124.3)


def test_estimate_duration_respects_minimum(monkeypatch):
    class C:
        class traffic:
            speech_words_per_sec = 2.0
    monkeypatch.setattr(radio_bus, "cfg", C())
    b = FrequencyBus(play_clip_fn=lambda *a, **k: None, stop_clip_fn=lambda: None)
    # 1 word -> max(1.2, 0.5) = 1.2
    assert b.estimate_duration("one") == pytest.approx(1.2)
    # 4 words -> max(1.2, 2.0) = 2.0
    assert b.estimate_duration("one two three four") == pytest.approx(2.0)


def test_set_user_tx():
    b = FrequencyBus(play_clip_fn=lambda *a, **k: None, stop_clip_fn=lambda: None)
    b.set_user_tx(True)
    assert b.user_transmitting is True
    b.set_user_tx(False)
    assert b.user_transmitting is False


# --- broadcast ---


def test_broadcast_plays_when_tuned(monkeypatch):
    bus, played, _stopped = _bus(monkeypatch)
    bus._current_tuned_mhz = 121.9
    asyncio.run(bus.broadcast(121.9, "ABC", "ATC", "hello world", "voice1"))
    assert len(played) == 1
    text, voice, start_sec, subtitle = played[0]
    assert text == "hello world"
    assert voice == "voice1"
    assert start_sec == 0.0
    assert subtitle is True  # ATC -> subtitle
    assert 121.9 in [float(k) for k in bus.active_tx] or not bus.active_tx  # removed after done


def test_broadcast_does_not_play_when_not_tuned(monkeypatch):
    bus, played, _stopped = _bus(monkeypatch)
    bus._current_tuned_mhz = 124.3  # different freq
    asyncio.run(bus.broadcast(121.9, "ABC", "ATC", "hello", "voice1"))
    assert played == []


def test_broadcast_tolerance_within_range_plays(monkeypatch):
    bus, played, _stopped = _bus(monkeypatch, tolerance=0.05)
    bus._current_tuned_mhz = 121.91  # within 0.05 of 121.9
    asyncio.run(bus.broadcast(121.9, "ABC", "AI_PILOT", "hello", "voice1"))
    assert len(played) == 1
    assert played[0][3] is False  # AI_PILOT -> no subtitle


def test_broadcast_outside_tolerance_does_not_play(monkeypatch):
    bus, played, _stopped = _bus(monkeypatch, tolerance=0.05)
    bus._current_tuned_mhz = 121.9
    asyncio.run(bus.broadcast(121.9 + 0.5, "ABC", "ATC", "hello", "voice1"))
    assert played == []


def test_broadcast_waits_for_user_to_stop_transmitting(monkeypatch):
    bus, played, _stopped = _bus(monkeypatch)
    bus._current_tuned_mhz = 121.9  # tuned, so it would play once unblocked
    async def scenario():
        bus.user_transmitting = True
        task = asyncio.create_task(bus.broadcast(121.9, "ABC", "ATC", "hi", "v"))
        await asyncio.sleep(0.05)
        assert played == []  # blocked while user transmitting
        bus.user_transmitting = False
        await task
        assert len(played) == 1  # played after user released
    asyncio.run(scenario())


# --- on_frequency_changed ---


def test_on_frequency_changed_off_stops_and_clears(monkeypatch):
    bus, _played, stopped = _bus(monkeypatch)
    bus._current_tuned_mhz = 121.9
    asyncio.run(bus.on_frequency_changed(None, False))
    assert stopped == [True]
    assert bus._current_tuned_mhz is None


def test_on_frequency_changed_same_powered_noop(monkeypatch):
    bus, _played, stopped = _bus(monkeypatch)
    bus._current_tuned_mhz = 121.9
    asyncio.run(bus.on_frequency_changed(121.9, True))
    assert stopped == []  # no change -> no stop


def test_on_frequency_changed_restarts_live_tx_when_remaining(monkeypatch):
    bus, played, _stopped = _bus(monkeypatch, min_join=0.6)
    import time
    # simulate an in-progress ATC transmission that just started
    bus.active_tx["121.900"] = LiveTransmission(
        frequency_mhz=121.9, callsign="ABC", sender_type="ATC",
        text="hello", voice_id="v", started_at=time.monotonic(), duration_sec=10.0)
    bus._current_tuned_mhz = 124.3  # was elsewhere, now tuning to 121.9
    asyncio.run(bus.on_frequency_changed(121.9, True))
    # restarted playback with a nonzero start offset and ATC subtitle
    assert len(played) == 1
    text, _voice, start_sec, subtitle = played[0]
    assert text == "hello"
    assert start_sec > 0.0
    assert subtitle is True


def test_on_frequency_changed_skips_join_when_too_late(monkeypatch):
    bus, played, _stopped = _bus(monkeypatch, min_join=0.6)
    import time
    # transmission nearly finished (remaining < min_join) -> do not rejoin
    bus.active_tx["121.900"] = LiveTransmission(
        frequency_mhz=121.9, callsign="ABC", sender_type="ATC",
        text="hello", voice_id="v",
        started_at=time.monotonic() - 9.9, duration_sec=10.0)
    bus._current_tuned_mhz = 124.3
    asyncio.run(bus.on_frequency_changed(121.9, True))
    assert played == []  # too little remaining, no rejoin