"""Tests for atc_engine.state (squawk generation and ATCState)."""
import pytest

from atc_engine.state import ATCState, generate_squawk


# --- generate_squawk ---


def test_generate_squawk_is_4_digits():
    for _ in range(100):
        sq = generate_squawk()
        assert len(sq) == 4
        assert sq.isdigit()


def test_generate_squawk_avoids_reserved_codes():
    reserved = {"7500", "7600", "7700", "1200", "7000", "0000"}
    for _ in range(500):
        assert generate_squawk() not in reserved


def test_generate_squawk_digits_only_0_7():
    # Squawk codes use octal digits 0-7 only
    for _ in range(200):
        assert all(ch in "01234567" for ch in generate_squawk())


def test_generate_squawk_terminates():
    # Should eventually return a valid code (not loop forever on reserved-only)
    assert len(generate_squawk()) == 4


# --- ATCState defaults ---


def test_atc_state_defaults():
    s = ATCState()
    assert s.current_airport is None
    assert s.last_role is None
    assert s.identified is False
    assert s.atis_verified is False
    assert s.squawk_assigned is False
    assert s.taxi_cleared is False
    assert s.takeoff_cleared is False
    assert s.landing_cleared is False
    assert s.taxi_in_cleared is False
    assert s.has_departed is False
    assert s.clearance_type is None
    assert s.assigned["pattern_dir"] == "left"
    assert s.assigned["squawk"] is None
    assert s.assigned["altitude"] is None
    assert s.assigned["runway"] is None
    assert len(s.radio_history) == 0


def test_atc_state_radio_history_maxlen():
    s = ATCState()
    for i in range(50):
        s.log_exchange(f"pilot {i}", f"atc {i}")
    assert len(s.radio_history) == 8  # maxlen=8


def test_atc_state_log_exchange_appends_pair():
    s = ATCState()
    s.log_exchange("hello", "hi")
    entries = list(s.radio_history)
    assert entries[0] == {"role": "user", "content": "hello"}
    assert entries[1] == {"role": "assistant", "content": "hi"}


# --- switch_role ---


def test_switch_role_sets_last_role():
    s = ATCState()
    s.switch_role("TWR")
    assert s.last_role == "TWR"


def test_switch_role_new_role_resets_identification():
    s = ATCState()
    s.last_role = "TWR"  # already tuned to a controller
    s.identified = True
    s.switch_role("GND")
    assert s.last_role == "GND"
    assert s.identified is False


def test_switch_role_first_role_from_none_does_not_reset():
    # Documented behavior: the very first role (last_role is None) does not reset identified,
    # because there was no previous controller. identified defaults to False anyway.
    s = ATCState()
    s.identified = True
    s.switch_role("APP")
    assert s.last_role == "APP"
    assert s.identified is True


def test_switch_role_same_role_keeps_identification():
    s = ATCState()
    s.identified = True
    s.last_role = "TWR"
    s.switch_role("TWR")
    assert s.identified is True


def test_switch_role_none_keeps_last_role():
    s = ATCState()
    s.last_role = "TWR"
    s.switch_role(None)
    assert s.last_role == "TWR"


def test_switch_role_first_role_does_not_reset():
    # First role set (last_role is None) should not reset identification
    s = ATCState()
    s.identified = True
    s.switch_role("APP")
    # last_role was None, so the `if self.last_role is not None` guard means no reset
    assert s.last_role == "APP"
    assert s.identified is True


# --- reset_for_new_airport ---


def test_reset_for_new_airport_clears_flags():
    s = ATCState()
    s.current_airport = "OLD"
    s.identified = True
    s.atis_verified = True
    s.taxi_cleared = True
    s.takeoff_cleared = True
    s.landing_cleared = True
    s.taxi_in_cleared = True
    s.switch_role("TWR")  # sets last_role

    s.reset_for_new_airport("NEW")
    assert s.current_airport == "NEW"
    assert s.last_role is None
    assert s.identified is False
    assert s.atis_verified is False
    assert s.taxi_cleared is False
    assert s.takeoff_cleared is False
    assert s.landing_cleared is False
    assert s.taxi_in_cleared is False
