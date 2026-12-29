"""Tests for traffic/manager.py pure logic (_get_freq, _pick_type)."""
import types

import pytest

import traffic.manager as manager
from traffic.classes import CLASSES, classify
from traffic.motion import Frame
from flightgear.models import AircraftContext, SimTelemetry


def _manager(monkeypatch, ai_models, ai_voices=None):
    monkeypatch.setattr(manager, "cfg", types.SimpleNamespace(
        traffic=types.SimpleNamespace(
            ai_models=ai_models,
            ai_voices=ai_voices or ["voice1"],
            callsigns=["ABC123"],
        ),
        debug=types.SimpleNamespace(),
    ))
    from audio.radio_bus import FrequencyBus
    bus = FrequencyBus(play_clip_fn=lambda *a, **k: None, stop_clip_fn=lambda: None)
    return manager.TrafficManager(bus)


def _ctx(facilities, com1=121.9):
    return AircraftContext(
        sim=SimTelemetry(com1=com1, lat=0.0, lon=0.0),
        phonetic_callsign="X", airport_icao="KJFK", airport_name="T",
        is_towered=True, facilities=facilities,
    )


# --- _get_freq ---


def test_get_freq_uses_twr(monkeypatch):
    m = _manager(monkeypatch, [])
    assert m._get_freq(_ctx({"TWR": 118.9, "GND": 121.9}), "TWR") == pytest.approx(118.9)


def test_get_freq_falls_back_to_gnd(monkeypatch):
    m = _manager(monkeypatch, [])
    assert m._get_freq(_ctx({"GND": 121.9}), "TWR") == pytest.approx(121.9)


def test_get_freq_handles_dict_freq(monkeypatch):
    m = _manager(monkeypatch, [])
    assert m._get_freq(_ctx({"TWR": {"freq": 123.45}}), "TWR") == pytest.approx(123.45)


def test_get_freq_unknown_role_falls_to_first_numeric(monkeypatch):
    m = _manager(monkeypatch, [])
    # DEL absent; falls back to TWR (first of TWR/GND)
    assert m._get_freq(_ctx({"TWR": 118.9, "APP": 124.3}), "DEL") == pytest.approx(118.9)


def test_get_freq_empty_facilities_returns_com1(monkeypatch):
    m = _manager(monkeypatch, [])
    assert m._get_freq(_ctx({}, com1=127.0), "TWR") == pytest.approx(127.0)


def test_get_freq_all_zero_facilities_returns_com1(monkeypatch):
    m = _manager(monkeypatch, [])
    # numeric 0 is not a valid freq -> com1
    assert m._get_freq(_ctx({"TWR": 0}, com1=125.0), "TWR") == pytest.approx(125.0)


# --- _pick_type ---


def test_pick_type_5x_prefers_light(monkeypatch):
    m = _manager(monkeypatch, ["Aircraft/B737/Models/B737.xml", "Aircraft/c172p/Models/c172p.xml"])
    for _ in range(30):
        path, perf = m._pick_type("5X-ABC")
        assert perf.name == "C172" or classify(path) == "light"


def test_pick_type_normal_prefers_jet_when_available(monkeypatch):
    m = _manager(monkeypatch, ["Aircraft/B737/Models/B737.xml", "Aircraft/c172p/Models/c172p.xml"])
    # non-5X picks from the jet pool (the c172 light is excluded when a jet exists)
    for _ in range(30):
        path, perf = m._pick_type("ABC123")
        assert "B737" in path


def test_pick_type_only_light_falls_back_to_light(monkeypatch):
    m = _manager(monkeypatch, ["Aircraft/c172p/Models/c172p.xml"])
    path, perf = m._pick_type("ABC123")
    assert classify(path) == "light"


def test_pick_type_returns_valid_perf(monkeypatch):
    m = _manager(monkeypatch, ["Aircraft/c172p/Models/c172p.xml", "Aircraft/B737/Models/B737.xml"])
    path, perf = m._pick_type("ABC123")
    assert isinstance(path, str) and path
    assert perf in (CLASSES["light"], CLASSES["medium"], CLASSES["heavy"])