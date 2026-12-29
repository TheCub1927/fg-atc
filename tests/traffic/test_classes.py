"""Tests for traffic.classes (aircraft classification and Perf)."""
import pytest

from traffic.classes import CLASSES, Perf, classify


# --- classify ---


def test_classify_balloon_is_none():
    assert classify("AI/Aircraft/balloon/balloon1.xml") is None
    assert classify("Aircraft/balloon/foo.xml") is None


def test_classify_light():
    assert classify("Aircraft/c172p/Models/c172p.xml") == "light"
    assert classify("Aircraft/C150/Models/C150.xml") == "light"
    assert classify("Aircraft/PA28/Models/PA28.xml") == "light"


def test_classify_hyphenated_pa28_not_matched():
    # Documented gap: keyword is "pa28" (no hyphen); a path containing "pa-28"
    # does not match and falls through to medium.
    assert classify("Aircraft/PA-28/Models/PA-28.xml") == "medium"


def test_classify_heavy():
    assert classify("Aircraft/A380/Models/A380.xml") == "heavy"
    assert classify("Aircraft/777/Models/777.xml") == "heavy"


def test_classify_regional():
    assert classify("Aircraft/CRJ/Models/CRJ.xml") == "regional"
    assert classify("Aircraft/Embraer/E145/Models/E145.xml") == "regional"
    assert classify("Aircraft/DASH8/Models/Q400.xml") == "regional"


def test_classify_e145_alone_not_matched():
    # Documented gap: regional keyword is "embraer", not "e145"; a bare E145 path
    # falls through to medium unless the model path also contains "embraer".
    assert classify("Aircraft/E145/Models/E145.xml") == "medium"


def test_classify_default_medium():
    # Unknown model -> medium
    assert classify("Aircraft/Unknown/Models/Foo.xml") == "medium"
    assert classify("") == "medium"


def test_classify_case_insensitive():
    assert classify("AIRCRAFT/C172P/MODELS/C172P.XML") == "light"


def test_classify_medium_default_for_737():
    # B738 is explicitly medium via default (not in any keyword list except maybe none)
    assert classify("Aircraft/737-800/Models/738.xml") == "medium"


# --- CLASSES structure ---


def test_classes_have_four_types():
    assert set(CLASSES.keys()) == {"light", "regional", "medium", "heavy"}


def test_perf_is_frozen_dataclass():
    with pytest.raises(Exception):
        CLASSES["light"].name = "X"


def test_perf_name_matches_key():
    for key, perf in CLASSES.items():
        assert perf.name == {
            "light": "C172",
            "regional": "E145",
            "medium": "B738",
            "heavy": "B772",
        }[key]


def test_perf_positive_fields():
    for perf in CLASSES.values():
        assert perf.size > 0
        assert perf.vr > 0
        assert perf.v_initial > 0
        assert perf.accel > 0
        assert perf.taxi_kt > 0
        assert perf.turn_radius > 0
        assert perf.min_run > 0
        assert perf.exit_min > 0


def test_perf_gear_ft_default_zero():
    # Classes defined without gear_ft should have 0.0
    for perf in CLASSES.values():
        assert perf.gear_ft == 0.0


def test_perf_heavy_has_longer_min_run_than_medium():
    assert CLASSES["heavy"].min_run > CLASSES["medium"].min_run
    assert CLASSES["medium"].min_run > CLASSES["light"].min_run
