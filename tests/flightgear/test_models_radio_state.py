"""Tests for flightgear.models (dataclasses) and flightgear.radio_state (station resolution)."""
import pytest

from flightgear import radio_state as radio_state_module
from flightgear.models import AircraftContext, SimTelemetry
from flightgear.radio_state import resolve_tuned_station

# --- SimTelemetry defaults ---


def test_sim_telemetry_defaults():
    t = SimTelemetry()
    assert t.fg_connected is False
    assert t.lat == 0.0
    assert t.lon == 0.0
    assert t.alt_msl == 3700.0
    assert t.ground_elev is None
    assert t.heading == 0.0
    assert t.groundspeed == 0.0
    assert t.on_ground is True
    assert t.wind_dir == 0
    assert t.wind_kts == 0
    assert t.com1 == 0.0
    assert t.radio_powered is True
    assert t.raw_callsign == "4XCHV"
    assert t.aircraft_type == "Cessna 172"
    assert t.destination == ""
    assert t.cruise_alt == 6000


def test_sim_telemetry_is_frozen():
    t = SimTelemetry()
    with pytest.raises(Exception):
        t.lat = 1.0


# --- AircraftContext defaults ---


def _make_ctx(**overrides):
    defaults = {
        "sim": SimTelemetry(),
        "phonetic_callsign": "Four X Charlie Hotel Victor",
        "airport_icao": "TEST",
        "airport_name": "Test Airport",
        "is_towered": True,
    }
    defaults.update(overrides)
    return AircraftContext(**defaults)


def test_aircraft_context_defaults():
    ctx = _make_ctx()
    assert ctx.facilities == {}
    assert ctx.active_facility is None
    assert ctx.runways == []
    assert ctx.dist_to_airport_nm == 0.0
    assert ctx.vfr_cruise_alt == 6500
    assert ctx.circuit_alt == 1000
    assert ctx.tuned_role is None
    assert ctx.traffic_summary == ""


def test_aircraft_context_accepts_facilities():
    ctx = _make_ctx(facilities={"TWR": 118.1})
    assert ctx.facilities["TWR"] == pytest.approx(118.1)


# --- resolve_tuned_station ---


@pytest.fixture
def fake_cfg(monkeypatch):
    """Patch flightgear.radio_state.cfg with a minimal deterministic config."""
    cfg = type("C", (), {})()
    cfg.debug = type("D", (), {"bypass_radio": False})()
    cfg.flightgear = type("F", (), {"freq_tolerance": 0.015})()
    monkeypatch.setattr(radio_state_module, "cfg", cfg)
    return cfg


def _ctx_with(com1, facilities, *, fg_connected=True, radio_powered=True):
    ctx = _make_ctx()
    ctx.sim = SimTelemetry(
        fg_connected=fg_connected,
        com1=com1,
        radio_powered=radio_powered,
        raw_callsign="ABC123",
    )
    ctx.facilities = facilities
    return ctx


def test_resolve_tuned_station_exact_match(fake_cfg):
    ctx = _ctx_with(118.1, {"TWR": 118.1, "GND": 121.9})
    connected, role, tuned = resolve_tuned_station(ctx, quiet=True)
    assert connected is True
    assert role == "TWR"
    assert tuned == pytest.approx(118.1)


def test_resolve_tuned_station_within_tolerance(fake_cfg):
    ctx = _ctx_with(118.11, {"TWR": 118.1})
    connected, role, _ = resolve_tuned_station(ctx, quiet=True)
    assert connected is True
    assert role == "TWR"


def test_resolve_tuned_station_wrong_frequency(fake_cfg):
    ctx = _ctx_with(130.0, {"TWR": 118.1})
    connected, role, tuned = resolve_tuned_station(ctx, quiet=True)
    assert connected is False
    assert role == "WRONG_FREQ"
    assert tuned == pytest.approx(130.0)


def test_resolve_tuned_station_offline(fake_cfg):
    ctx = _ctx_with(118.1, {"TWR": 118.1}, fg_connected=False)
    connected, role, _ = resolve_tuned_station(ctx, quiet=True)
    assert connected is False
    assert role == "OFFLINE"


def test_resolve_tuned_station_unpowered(fake_cfg):
    ctx = _ctx_with(118.1, {"TWR": 118.1}, radio_powered=False)
    connected, role, _ = resolve_tuned_station(ctx, quiet=True)
    assert connected is False
    assert role == "UNPOWERED"


def test_resolve_tuned_station_bypass_radio(fake_cfg):
    fake_cfg.debug.bypass_radio = True
    ctx = _make_ctx()
    ctx.active_facility = "GND"
    ctx.sim = SimTelemetry(com1=121.9)
    connected, role, tuned = resolve_tuned_station(ctx, quiet=True)
    assert connected is True
    assert role == "GND"
    assert tuned == pytest.approx(121.9)


def test_resolve_tuned_station_bypass_radio_no_facility(fake_cfg):
    fake_cfg.debug.bypass_radio = True
    ctx = _make_ctx()
    ctx.active_facility = None
    connected, role, _ = resolve_tuned_station(ctx, quiet=True)
    assert connected is True
    assert role == "TWR"


def test_resolve_tuned_station_first_matching_role_wins(fake_cfg):
    # facilities dict order: TWR first; com1 matches both TWR and GND -> TWR
    ctx = _ctx_with(118.1, {"GND": 118.1, "TWR": 118.1})
    connected, role, _ = resolve_tuned_station(ctx, quiet=True)
    assert connected is True
    assert role == "GND"  # first in iteration order
