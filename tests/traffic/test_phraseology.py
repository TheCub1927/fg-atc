"""Tests for traffic.phraseology and flightgear.client.callsign_to_phonetic."""
import pytest

from flightgear.client import callsign_to_phonetic
from traffic.phraseology import AIPhraseology


# --- callsign_to_phonetic (in flightgear/client.py) ---


def test_callsign_alphabet():
    # client.py uses "X-Ray" (with hyphen) for X
    assert callsign_to_phonetic("4XCHV") == "Four X-Ray Charlie Hotel Victor"


def test_callsign_digits_phonetic():
    assert callsign_to_phonetic("1234") == "One Two Three Four"


def test_callsign_niner():
    # 9 -> Niner
    assert "Niner" in callsign_to_phonetic("9")


def test_callsign_uppercase_and_clean():
    # Non-alnum stripped, uppercased
    assert callsign_to_phonetic("abc-def") == "Alpha Bravo Charlie Delta Echo Foxtrot"


def test_callsign_empty():
    assert callsign_to_phonetic("") == ""


# --- AIPhraseology ---


def test_request_taxi_returns_pair():
    pilot, atc = AIPhraseology.request_taxi("4XCHV", "GATE 1", "Alpha", "17")
    assert isinstance(pilot, str) and pilot
    assert isinstance(atc, str) and atc
    # Both should reference the callsign and runway
    assert "Gate One" in pilot or "GATE 1" in pilot
    assert "Runway One Seven" in atc or "RWY 17" in atc or "17" in atc


def test_request_taxi_alternate_templates_are_valid():
    # All templates should mention the spot and ATIS letter
    for _ in range(20):
        pilot, atc = AIPhraseology.request_taxi("ABC123", "STAND 22", "Tango", "05")
        assert "Stand Two Two" in pilot or "STAND 22" in pilot
        assert "05" in atc


def test_ready_for_departure_returns_pair():
    pilot, atc = AIPhraseology.ready_for_departure("ABC123", "27")
    assert "Runway Two Seven" in pilot or "27" in pilot
    assert "cleared for takeoff" in atc.lower()


def test_report_final_includes_distance():
    pilot, atc = AIPhraseology.report_final("ABC123", "35", 5.0)
    assert "5" in pilot
    assert "cleared to land" in atc.lower()


def test_report_final_integer_distance():
    # report_final randomly picks a template; some omit the distance. Verify that
    # whenever a distance is shown it is formatted as an integer, never a float.
    pilots = {AIPhraseology.report_final("ABC123", "09", 10.0)[0] for _ in range(50)}
    assert any("10" in p and "10.0" not in p for p in pilots), pilots
    assert all("10.0" not in p for p in pilots), pilots


def test_runway_vacated_returns_pair():
    pilot, atc = AIPhraseology.runway_vacated("ABC123", "17", "GATE 3")
    assert "vacated Runway One Seven" in pilot or "17" in pilot
    assert "taxi to Gate Three" in atc or "GATE 3" in atc
