"""Tests for atc_engine.rules landing / go-around decisions."""
import math
from types import SimpleNamespace

from atc_engine.rules import _on_short_final, landing
from atc_engine.runway import runway_state


def _sim(lat, lon, alt_msl, heading, on_ground=False, ground_elev=0.0):
    return SimpleNamespace(
        lat=lat, lon=lon, alt_msl=alt_msl, ground_elev=ground_elev,
        heading=heading, on_ground=on_ground, groundspeed=60.0,
    )


def _ctx(lat, lon, alt_msl, heading, on_ground=False, ground_elev=0.0):
    return SimpleNamespace(
        sim=_sim(lat, lon, alt_msl, heading, on_ground, ground_elev),
        phonetic_callsign="TEST",
        airport_name="Test International",
        facilities={"TWR": 118.9, "GND": 121.9},
    )


def _state(rwy_obj, landing_cleared=False):
    return SimpleNamespace(
        assigned={"runway": "30", "runway_obj": rwy_obj, "pattern_dir": "left"},
        landing_cleared=landing_cleared,
    )


def _call(lat, lon, alt_msl, heading, rwy_obj, on_ground=False, ground_elev=0.0,
          landing_cleared=False):
    from atc_engine.rules import Call

    return Call(_ctx(lat, lon, alt_msl, heading, on_ground, ground_elev),
                _state(rwy_obj, landing_cleared), "final")


def _point_1nm_from(threshold_lat, threshold_lon, bearing_deg):
    """Position 1 NM from threshold along the given bearing."""
    dlat = 1.0 * math.cos(math.radians(bearing_deg)) / 60.0
    dlon = 1.0 * math.sin(math.radians(bearing_deg)) / (60.0 * math.cos(math.radians(threshold_lat)))
    return threshold_lat + dlat, threshold_lon + dlon


RWY_30 = {"id": "30", "lat": 40.0, "lon": -73.0, "heading": 30.0,
          "length_m": 3000.0, "displaced_threshold_m": 0.0}


def test_on_short_final_true_when_close_low_aligned():
    lat, lon = _point_1nm_from(40.0, -73.0, 30.0)
    assert _on_short_final(_call(lat, lon, 300.0, 210.0, RWY_30)) is True


def test_on_short_final_false_when_far():
    assert _on_short_final(_call(40.05, -73.0, 300.0, 210.0, RWY_30)) is False


def test_on_short_final_false_when_high():
    lat, lon = _point_1nm_from(40.0, -73.0, 30.0)
    assert _on_short_final(_call(lat, lon, 2000.0, 210.0, RWY_30)) is False


def test_on_short_final_false_when_misaligned():
    lat, lon = _point_1nm_from(40.0, -73.0, 30.0)
    # heading 030 (outbound), not inbound 210
    assert _on_short_final(_call(lat, lon, 300.0, 30.0, RWY_30)) is False


def test_landing_goes_around_on_short_final_with_runway_occupied():
    runway_state.traffic_reason = "traffic on runway, American Seven Five Seven"
    try:
        lat, lon = _point_1nm_from(40.0, -73.0, 30.0)
        c = _call(lat, lon, 300.0, 210.0, RWY_30)
        reply = landing(c)
        assert "go around" in reply, reply
        assert c.state.landing_cleared is False
    finally:
        runway_state.traffic_reason = ""


def test_landing_continues_approach_when_not_short_final():
    runway_state.traffic_reason = "traffic on runway, American Seven Five Seven"
    try:
        c = _call(40.05, -73.0, 1500.0, 210.0, RWY_30)
        reply = landing(c)
        assert "continue approach" in reply, reply
        assert "go around" not in reply
        assert c.state.landing_cleared is False
    finally:
        runway_state.traffic_reason = ""
