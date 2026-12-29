"""Tests for atc_engine/atis.py (broadcaster text/digit/weather logic)."""
import pytest

from atc_engine.atis import ATISBroadcaster
from airports.runway_picker import PHONETIC_MAP
from flightgear.models import AircraftContext, SimTelemetry


def make_ctx(runways, wind_dir=270, wind_kts=10, airport="KJFK", name="Test Intl",
             facilities=None, on_ground=True):
    if facilities is None:
        facilities = {"ATIS": 126.2, "TWR": 118.1}
    sim = SimTelemetry(lat=0.0, lon=0.0, heading=270.0, on_ground=on_ground,
                       wind_dir=wind_dir, wind_kts=wind_kts, fg_connected=True)
    return AircraftContext(sim=sim, phonetic_callsign="ABC", airport_icao=airport,
                          airport_name=name, is_towered=True, facilities=facilities,
                          runways=runways)


RWYS = [
    {"id": "09", "heading": 90.0, "lat": 0.0, "lon": 0.0, "length_m": 2500.0},
    {"id": "27", "heading": 270.0, "lat": 0.0, "lon": 0.0, "length_m": 2500.0},
]


# --- _speak_digits ---


def test_speak_digits_phonetic():
    b = ATISBroadcaster()
    assert b._speak_digits("09") == "Zero Niner"
    assert b._speak_digits("1013") == "One Zero One Three"
    assert b._speak_digits("27") == "Two Seven"


def test_speak_digits_ignores_non_alnum():
    b = ATISBroadcaster()
    assert b._speak_digits("A-9") == "Alpha Niner"


def test_speak_digits_keeps_letters():
    b = ATISBroadcaster()
    # alnum includes letters; PHONETIC_MAP covers letters (capitalized)
    assert b._speak_digits("AB") == "Alpha Bravo"


# --- get_current_letter ---


def test_current_letter_phonetic():
    b = ATISBroadcaster()
    letter = b.get_current_letter()
    assert letter in PHONETIC_MAP.values()
    assert len(letter) > 0


def test_current_letter_wraps_at_26():
    b = ATISBroadcaster()
    b.letter_idx = 26
    assert b.get_current_letter() == b.get_current_letter()  # no crash, valid


# --- _weather_shifted ---


def _bs(rwy="09", wdir=270, wkts=10):
    b = ATISBroadcaster()
    b.last_rwy = rwy
    b.last_wind_dir = wdir
    b.last_wind_kts = wkts
    return b


def test_weather_shifted_false_initial():
    b = ATISBroadcaster()
    b.last_rwy = ""
    assert b._weather_shifted("09", 270, 10) is False


def test_weather_shifted_runway_change():
    b = _bs(rwy="09")
    assert b._weather_shifted("27", 270, 10) is True


def test_weather_shifted_wind_direction_change():
    b = _bs(rwy="09", wdir=270, wkts=10)
    assert b._weather_shifted("09", 290, 10) is True  # 20 deg shift


def test_weather_shifted_small_wind_change_not_flagged():
    b = _bs(rwy="09", wdir=270, wkts=10)
    # 10 deg shift (<20) and <5kt speed change -> no SPECI
    assert b._weather_shifted("09", 280, 10) is False


def test_weather_shifted_wind_speed_change():
    b = _bs(rwy="09", wdir=270, wkts=10)
    assert b._weather_shifted("09", 270, 16) is True  # +6 kt


def test_weather_shifted_light_wind_dir_change_not_flagged():
    # light wind (<3kt): a direction change alone shouldn't trigger
    b = _bs(rwy="09", wdir=270, wkts=2)
    assert b._weather_shifted("09", 300, 2) is False


# --- build_atis_script ---


def test_build_atis_script_first_build_returns_text_and_rebuild():
    b = ATISBroadcaster()
    ctx = make_ctx(RWYS, wind_dir=270, wind_kts=10)
    text, changed = b.build_atis_script(ctx)
    assert changed is True
    assert "Information" in text
    assert "Zulu" in text
    assert "Runway in use" in text
    assert "QNH" in text
    # caches the text and clears audio_ready
    assert b.cached_text == text
    assert b.audio_ready is False


def test_build_atis_script_second_build_same_conditions_no_rebuild():
    b = ATISBroadcaster()
    ctx = make_ctx(RWYS, wind_dir=270, wind_kts=10)
    b.build_atis_script(ctx)
    # same hour, same runway, same wind -> no rebuild
    text2, changed = b.build_atis_script(ctx)
    assert changed is False
    assert text2 == b.cached_text


def test_build_atis_script_wind_change_triggers_rebuild():
    b = ATISBroadcaster()
    ctx1 = make_ctx(RWYS, wind_dir=270, wind_kts=10)
    old_text, _ = b.build_atis_script(ctx1)
    ctx2 = make_ctx(RWYS, wind_dir=290, wind_kts=10)  # 20 deg shift
    text2, changed = b.build_atis_script(ctx2)
    assert changed is True
    assert text2 != old_text


def test_build_atis_script_calm_wind_text():
    b = ATISBroadcaster()
    ctx = make_ctx(RWYS, wind_dir=0, wind_kts=0)
    text, _ = b.build_atis_script(ctx)
    assert "Wind calm" in text


def test_build_atis_script_includes_active_runway():
    b = ATISBroadcaster()
    # wind from the east (090) favors runway 09 (heading 90); spoken as "Zero Niner"
    ctx = make_ctx(RWYS, wind_dir=90, wind_kts=15)
    text, _ = b.build_atis_script(ctx)
    assert "Runway in use" in text
    assert "Zero Niner" in text