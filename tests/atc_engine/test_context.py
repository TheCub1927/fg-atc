"""Tests for atc_engine/context.py build_aircraft_context (mocked deps)."""
import pytest

import atc_engine.context as context
from flightgear.models import SimTelemetry


def _sim(**kw):
    base = dict(lat=40.0, lon=-73.0, ground_elev=100.0, raw_callsign="4XCHV",
                fg_connected=True)
    base.update(kw)
    return SimTelemetry(**base)


def _patch(monkeypatch, sim, icao="KJFK", dist=5.0, apt_info=None):
    monkeypatch.setattr(context, "get_sim_telemetry", lambda: sim)
    monkeypatch.setattr(context, "find_nearest_airport_icao", lambda lat, lon: (icao, dist))
    if apt_info is None:
        apt_info = {"icao": icao, "name": "Test Intl", "elevation_ft": 100,
                    "runways": [{"id": "09"}], "frequencies": {"TWR": 118.9},
                    "is_towered": True, "active_facility": "TWR"}
    monkeypatch.setattr(context, "get_airport_info", lambda i: apt_info)


def test_build_context_maps_fields(monkeypatch):
    _patch(monkeypatch, _sim())
    ctx = context.build_aircraft_context()
    assert ctx.airport_icao == "KJFK"
    assert ctx.airport_name == "Test Intl"
    assert ctx.is_towered is True
    assert ctx.facilities == {"TWR": 118.9}
    assert ctx.runways == [{"id": "09"}]
    assert ctx.dist_to_airport_nm == 5.0
    assert ctx.phonetic_callsign == "Four X-Ray Charlie Hotel Victor"


def test_build_context_circuit_alt_from_ground_elev(monkeypatch):
    # ground_elev 100 -> circuit_alt = round((100+1000)/100)*100 = 1100
    _patch(monkeypatch, _sim(ground_elev=100.0))
    ctx = context.build_aircraft_context()
    assert ctx.circuit_alt == 1100


def test_build_context_circuit_alt_rounds_to_100(monkeypatch):
    # ground_elev 150 -> (150+1000)/100 = 11.5 -> round 12 -> 1200
    _patch(monkeypatch, _sim(ground_elev=150.0))
    ctx = context.build_aircraft_context()
    assert ctx.circuit_alt == 1200


def test_build_context_vfr_cruise_alt(monkeypatch):
    # ground_elev 100 -> (100+2700)/1000 = 2.8 -> round 3 -> 3*1000+500 = 3500
    _patch(monkeypatch, _sim(ground_elev=100.0))
    ctx = context.build_aircraft_context()
    assert ctx.vfr_cruise_alt == 3500


def test_build_context_uses_airport_elevation_when_ground_elev_none(monkeypatch):
    # ground_elev None -> falls back to apt_info elevation_ft (100)
    _patch(monkeypatch, _sim(ground_elev=None))
    ctx = context.build_aircraft_context()
    assert ctx.circuit_alt == 1100  # same as 100ft elevation


def test_build_context_disconnected_uses_default_airport(monkeypatch):
    _patch(monkeypatch, _sim(fg_connected=False), icao="DEFAULT", dist=0.0)
    monkeypatch.setattr(context.cfg.debug, "default_airport", "DEFAULT")
    monkeypatch.setattr(context.cfg.debug, "bypass_radio", True)
    ctx = context.build_aircraft_context()
    assert ctx.airport_icao == "DEFAULT"
    assert ctx.dist_to_airport_nm == 0.0


def test_build_context_disconnected_not_bypassing_is_unknown(monkeypatch):
    _patch(monkeypatch, _sim(fg_connected=False), icao="UNKNOWN", dist=0.0)
    monkeypatch.setattr(context.cfg.debug, "bypass_radio", False)
    ctx = context.build_aircraft_context()
    assert ctx.airport_icao == "UNKNOWN"


def test_build_context_nearest_called_with_sim_position(monkeypatch):
    calls = {}
    def fake_find(lat, lon):
        calls["lat"], calls["lon"] = lat, lon
        return "KJFK", 1.0
    monkeypatch.setattr(context, "get_sim_telemetry", lambda: _sim(lat=41.0, lon=-72.0))
    monkeypatch.setattr(context, "find_nearest_airport_icao", fake_find)
    monkeypatch.setattr(context, "get_airport_info", lambda i: {"icao": i, "name": "X",
                 "elevation_ft": 0, "runways": [], "frequencies": {}, "is_towered": False,
                 "active_facility": "TRAFFIC"})
    ctx = context.build_aircraft_context()
    assert calls == {"lat": 41.0, "lon": -72.0}
    assert ctx.dist_to_airport_nm == 1.0