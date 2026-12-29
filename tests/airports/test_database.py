"""Tests for airports/database.py (_fix_runways pure, get_airport_info mocked sqlite cache)."""
import sqlite3

import pytest

import airports.database as db


# --- _fix_runways (pure) ---


def test_fix_runways_sets_length_from_opposite_ends():
    # Two runways heading the same direction, one at each end -> distance between is the length.
    # Use a simple geometry: runway A at lon 0 heading 0 (north), runway B at lon 0 but 2000m north.
    # offset computes along-track distance between the two references.
    rws = [
        {"id": "09", "heading": 0.0, "lat": 0.0, "lon": 0.0, "length_m": 0.0},
        {"id": "27", "heading": 180.0, "lat": 0.018, "lon": 0.0, "length_m": 0.0},  # ~2000m north
    ]
    db._fix_runways(rws)
    # both should get a length near 2000m (the distance between the ends)
    for r in rws:
        assert r["length_m"] == pytest.approx(2000.0, abs=50.0)


def test_fix_runways_leaves_already_set_length_when_no_pair():
    # A single runway with no opposite counterpart keeps its length.
    rws = [{"id": "09", "heading": 90.0, "lat": 0.0, "lon": 0.0, "length_m": 1500.0}]
    db._fix_runways(rws)
    assert rws[0]["length_m"] == pytest.approx(1500.0)


def test_fix_runways_centres_opposite_pair_at_same_point():
    # Two opposite-heading runways whose "ends" coincide at one point are recentred by half
    # their length along their own headings, so they end up separated along the axis.
    rws = [
        {"id": "09", "heading": 0.0, "lat": 0.0, "lon": 0.0, "length_m": 1000.0},
        {"id": "27", "heading": 180.0, "lat": 0.0, "lon": 0.0, "length_m": 1000.0},
    ]
    db._fix_runways(rws)
    # 09 (heading north) should move south by ~500m; 27 (heading south) should move north
    assert rws[0]["lat"] == pytest.approx(-500.0 / 111320.0, abs=1e-6)
    assert rws[1]["lat"] == pytest.approx(+500.0 / 111320.0, abs=1e-6)
    # they are now separated by roughly their full length (~1000m)
    sep = abs(rws[1]["lat"] - rws[0]["lat"]) * 111320.0
    assert sep == pytest.approx(1000.0, abs=50.0)


# --- get_airport_info (mocked navdata sqlite) ---


SCHEMA = """
CREATE TABLE positioned (rowid INTEGER PRIMARY KEY, ident TEXT, type INTEGER, name TEXT,
                        lat REAL, lon REAL, elev_m REAL, airport INTEGER);
CREATE TABLE runway (rowid INTEGER PRIMARY KEY, airport INTEGER, heading REAL, lat REAL,
                    lon REAL, length_ft REAL, displaced_threshold REAL);
CREATE TABLE comm (rowid INTEGER PRIMARY KEY, type TEXT, name TEXT, freq_khz REAL);
"""


def _make_cache(path, airport_rowid=1, airport_ident="KJFK", name="John F Kennedy Intl",
                elev_m=13.0, runways=None, comms=None):
    """Build a navdata cache shaped like FlightGear's:
    positioned holds airport (type 1) AND runway/comm entries (rowid == runway/comm rowid,
    ident = runway id / name = station name, airport = airport rowid).
    """
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    # airport row (rowid 1) -- used by the name/elevation query
    conn.execute("INSERT INTO positioned (rowid, ident, type, name, lat, lon, elev_m, airport) "
                 "VALUES (?, ?, 1, ?, 40.0, -73.0, ?, ?)",
                 (airport_rowid, airport_ident, name, elev_m, airport_rowid))
    if runways is None:
        runways = [
            ("09", 90.0, 40.0, -73.0, 2500.0, 0.0),
            ("27", 270.0, 40.0, -73.0, 2500.0, 0.0),
        ]
    # runway entries: positioned row (airport=airport_rowid, ident=runway id) joined to runway row by rowid
    for i, (ident, hdg, lat, lon, length, disp) in enumerate(runways, start=2):
        conn.execute("INSERT INTO positioned (rowid, ident, type, name, lat, lon, elev_m, airport) "
                     "VALUES (?, ?, 15, '', ?, ?, 0, ?)",
                     (i, ident, lat, lon, airport_rowid))
        conn.execute("INSERT INTO runway (rowid, airport, heading, lat, lon, length_ft, displaced_threshold) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (i, airport_rowid, hdg, lat, lon, length, disp))
    if comms is None:
        comms = [
            ("ATIS", "KJFK ATIS", 50, 126200),
            ("TWR", "KJFK Tower", 54, 118900),
            ("GND", "KJFK Ground", 53, 121900),
        ]
    # comm entries: positioned row (airport=airport_rowid, name=station, type=code) joined to comm by rowid
    base = 100
    for i, (ctype, cname, code, freq) in enumerate(comms, start=base):
        conn.execute("INSERT INTO positioned (rowid, ident, type, name, lat, lon, elev_m, airport) "
                     "VALUES (?, '', ?, ?, 0, 0, 0, ?)",
                     (i, code, cname, airport_rowid))
        conn.execute("INSERT INTO comm (rowid, type, name, freq_khz) VALUES (?, ?, ?, ?)",
                     (i, ctype, cname, freq))
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def navdata_cache(tmp_path, monkeypatch):
    path = str(tmp_path / "navdata_test.cache")
    _make_cache(path)
    monkeypatch.setattr(db, "_find_navdata_cache", lambda: path)
    monkeypatch.setattr(db, "_load_global_frequencies", lambda: {})
    monkeypatch.setattr(db, "_load_scenery_apt_frequencies", lambda: {})
    db.get_airport_info.cache_clear()
    yield path
    db.get_airport_info.cache_clear()


def test_get_airport_info_basic(navdata_cache):
    info = db.get_airport_info("KJFK")
    assert info["icao"] == "KJFK"
    assert info["name"] == "John F Kennedy International"  # Intl -> International, title-cased
    assert info["elevation_ft"] == pytest.approx(13 * 3.28084, abs=1.0)
    assert info["is_towered"] is True
    assert info["active_facility"] == "TWR"


def test_get_airport_info_frequencies(navdata_cache):
    info = db.get_airport_info("KJFK")
    assert info["frequencies"]["ATIS"] == pytest.approx(126.2, abs=0.001)
    assert info["frequencies"]["TWR"] == pytest.approx(118.9, abs=0.001)
    assert info["frequencies"]["GND"] == pytest.approx(121.9, abs=0.001)


def test_get_airport_info_runways_present(navdata_cache):
    info = db.get_airport_info("KJFK")
    ids = {r["id"] for r in info["runways"]}
    assert "09" in ids
    assert "27" in ids
    for r in info["runways"]:
        assert r["heading"] in (90.0, 270.0)


def test_get_airport_info_unknown_icao_returns_defaults(navdata_cache):
    info = db.get_airport_info("ZZZZ")
    # not in cache -> minimal defaults, no runways/freqs
    assert info["icao"] == "ZZZZ"
    assert info["runways"] == []
    assert info["frequencies"] == {}


def test_get_airport_info_uppercases_and_strips(navdata_cache):
    info = db.get_airport_info("  kjfk ")
    assert info["icao"] == "KJFK"
    assert info["name"] != "UNKNOWN"


def test_get_airport_info_non_towered_adds_ctaf(tmp_path, monkeypatch):
    # Only ATIS (no tower/ground/approach/departure) -> non-towered, gets CTFAP default.
    path = str(tmp_path / "navdata_non_towered.cache")
    _make_cache(path, comms=[("ATIS", "KJFK ATIS", 50, 126200)])
    monkeypatch.setattr(db, "_find_navdata_cache", lambda: path)
    monkeypatch.setattr(db, "_load_global_frequencies", lambda: {})
    monkeypatch.setattr(db, "_load_scenery_apt_frequencies", lambda: {})
    db.get_airport_info.cache_clear()
    info = db.get_airport_info("KJFK")
    assert info["is_towered"] is False
    assert info["active_facility"] == "TRAFFIC"
    assert info["frequencies"]["ATIS"] == pytest.approx(126.2, abs=0.001)
    assert info["frequencies"]["CTAF"] == pytest.approx(122.8)
    db.get_airport_info.cache_clear()


def test_get_airport_info_no_cache_returns_defaults(monkeypatch):
    monkeypatch.setattr(db, "_find_navdata_cache", lambda: None)
    monkeypatch.setattr(db, "_load_global_frequencies", lambda: {})
    monkeypatch.setattr(db, "_load_scenery_apt_frequencies", lambda: {})
    db.get_airport_info.cache_clear()
    info = db.get_airport_info("KJFK")
    # early return when no cache: minimal defaults, no CTFAP default injected
    assert info["icao"] == "KJFK"
    assert info["runways"] == []
    assert info["frequencies"] == {}
    assert info["is_towered"] is False
    assert info["active_facility"] == "TRAFFIC"