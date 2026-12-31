"""Tests for the runway-vacated / taxi-to-apron reply (heading + occupancy guards)."""
from types import SimpleNamespace

from atc_engine.rules import Call, vacated


def _ctx(tuned_role=None, facilities=None, heading=0.0, on_ground=True, callsign="TEST"):
    return SimpleNamespace(
        phonetic_callsign=callsign,
        airport_name="Test International",
        airport_icao="TEST",
        facilities=facilities or {},
        tuned_role=tuned_role,
        sim=SimpleNamespace(on_ground=on_ground, heading=heading, lat=0.0, lon=0.0),
    )


def _state():
    return SimpleNamespace(assigned={"runway": "17", "pattern_dir": "left"})


def test_vacated_sequences_when_first_taxiway_occupied(monkeypatch):
    monkeypatch.setattr("atc_engine.rules.find_taxi_to_apron", lambda *a, **k: ["A"])
    c = Call(_ctx(), _state(), "vacated runway 17", occupied={"A"})
    reply = vacated(c)
    assert "hold position" in reply and "give way" in reply
    assert "taxi to the apron" not in reply


def test_vacated_gives_taxi_to_apron_when_clear(monkeypatch):
    monkeypatch.setattr("atc_engine.rules.find_taxi_to_apron", lambda *a, **k: ["A"])
    c = Call(_ctx(), _state(), "vacated runway 17", occupied=set())
    reply = vacated(c)
    assert "taxi to the apron" in reply


def test_vacated_heading_and_occupied_are_passed_to_router(monkeypatch):
    seen = {}

    def fake(icao, lat, lon, pilot_request="", active_rwy_id="", ac_heading=None, occupied=None):
        seen["ac_heading"] = ac_heading
        seen["occupied"] = set(occupied) if occupied is not None else None
        return ["A"]

    monkeypatch.setattr("atc_engine.rules.find_taxi_to_apron", fake)
    c = Call(_ctx(heading=270.0), _state(), "vacated runway 17", occupied={"B"}, ac_heading=270.0)
    vacated(c)
    assert seen["ac_heading"] == 270.0
    assert seen["occupied"] == {"B"}
