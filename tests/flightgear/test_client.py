"""Tests for flightgear/client.py (callsign phonetic + telemetry parsing)."""
import pytest

import flightgear.client as client
from flightgear.client import callsign_to_phonetic, get_sim_telemetry


# --- callsign_to_phonetic ---


def test_callsign_basic():
    assert callsign_to_phonetic("4XCHV") == "Four X-Ray Charlie Hotel Victor"


def test_callsign_uppercases_and_strips_punctuation():
    assert callsign_to_phonetic("4-xchv") == "Four X-Ray Charlie Hotel Victor"


def test_callsign_digits_use_niner_for_nine():
    assert callsign_to_phonetic("9") == "Niner"
    assert callsign_to_phonetic("91") == "Niner One"


def test_callsign_empty_or_punctuation_only():
    assert callsign_to_phonetic("") == ""
    assert callsign_to_phonetic("---") == ""


def test_callsign_unknown_char_passes_through():
    # alnum filter keeps alphanumerics; a char not in the map (shouldn't happen for alnum)
    # but test that a lowercase letter maps to its phonetic
    assert callsign_to_phonetic("abc") == "Alpha Bravo Charlie"


# --- get_sim_telemetry (mocked receiver) ---


def _full_packet(overrides=None):
    p = ["47.0", "-73.0", "1000.0", "100.0", "270.0", "120.0", "1", "270", "10",
         "121.900", "1", "0", "4XCHV", "Cessna 172", "KJFK", "10000"]
    for i, v in (overrides or {}).items():
        p[int(i)] = v
    return p


class _FakeReceiver:
    def __init__(self, connected, parts):
        self._connected = connected
        self._parts = parts

    def get_snapshot(self):
        return self._connected, self._parts


def _patch_receiver(monkeypatch, connected, parts):
    monkeypatch.setattr(client, "get_receiver", lambda: _FakeReceiver(connected, parts))
    monkeypatch.setattr(client, "_was_connected", True)


def test_get_sim_telemetry_parses_packet(monkeypatch):
    _patch_receiver(monkeypatch, True, _full_packet())
    t = get_sim_telemetry()
    assert t.fg_connected is True
    assert t.lat == pytest.approx(47.0)
    assert t.lon == pytest.approx(-73.0)
    assert t.alt_msl == pytest.approx(1000.0)
    assert t.ground_elev == pytest.approx(100.0)
    assert t.heading == pytest.approx(270.0)
    assert t.groundspeed == pytest.approx(120.0)
    assert t.on_ground is True
    assert t.wind_dir == 270
    assert t.wind_kts == 10
    assert t.com1 == pytest.approx(121.9)
    assert t.radio_powered is True
    assert t.raw_callsign == "4XCHV"
    assert t.aircraft_type == "Cessna 172"
    assert t.destination == "KJFK"
    assert t.cruise_alt == 10000


def test_get_sim_telemetry_on_ground_zero(monkeypatch):
    _patch_receiver(monkeypatch, True, _full_packet({6: "0"}))
    assert get_sim_telemetry().on_ground is False


def test_get_sim_telemetry_radio_off(monkeypatch):
    _patch_receiver(monkeypatch, True, _full_packet({10: "0"}))
    assert get_sim_telemetry().radio_powered is False


def test_get_sim_telemetry_falls_back_callsign_and_aircraft(monkeypatch):
    _patch_receiver(monkeypatch, True, _full_packet({12: "", 13: ""}))
    monkeypatch.setattr(client.cfg.pilot, "callsign", "4XZZZ")
    monkeypatch.setattr(client.cfg.pilot, "aircraft", "B738")
    t = get_sim_telemetry()
    assert t.raw_callsign == "4XZZZ"
    assert t.aircraft_type == "B738"


def test_get_sim_telemetry_cruise_alt_default_when_empty(monkeypatch):
    _patch_receiver(monkeypatch, True, _full_packet({15: ""}))
    assert get_sim_telemetry().cruise_alt == 6000


def test_get_sim_telemetry_not_connected(monkeypatch):
    _patch_receiver(monkeypatch, False, None)
    t = get_sim_telemetry()
    assert t.fg_connected is False
    assert t.lat == 0.0


def test_get_sim_telemetry_empty_packet_treated_disconnected(monkeypatch):
    # fg_connected False but a partial packet -> returns default SimTelemetry
    _patch_receiver(monkeypatch, False, ["1", "2"])
    t = get_sim_telemetry()
    assert t.fg_connected is False