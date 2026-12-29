"""Shared pytest fixtures and configuration for fg-ai-atc tests.

Many modules import `from config import cfg` and read paths / settings at import time.
We build a deterministic in-memory config so tests never depend on the real config.toml
or network access.
"""
import os
import sys
import json
import importlib.util
import tempfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from unittest.mock import MagicMock

# Make the project root importable regardless of where pytest is invoked from.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _install_stub(dotted: str) -> None:
    """Register `dotted` (and any missing parents) as stub modules."""
    parts = dotted.split(".")
    for i in range(1, len(parts) + 1):
        name = ".".join(parts[:i])
        if name in sys.modules:
            continue
        try:
            found = importlib.util.find_spec(name)
        except (ImportError, ValueError):
            found = None
        if found is not None:
            continue
        stub = ModuleType(name)
        stub.__getattr__ = lambda attr: MagicMock()  # type: ignore[attr-defined]
        if i < len(parts):
            stub.__path__ = []  # type: ignore[attr-defined]  # treat as package
        sys.modules[name] = stub


def _stub_missing_optional_modules():
    """Stub optional third-party deps that aren't installed in every environment.

    fg-ai-atc imports these at module import time (groq for the LLM, edge_tts for TTS,
    pynput for the PTT hotkey, faster_whisper for STT). Tests exercise pure/mocked logic
    and don't need the real libraries, so provide lightweight stand-ins when absent.
    """
    for dotted in (
        "groq", "groq.types", "groq.types.chat",
        "edge_tts", "pynput", "sounddevice", "faster_whisper", "whisper",
        "keyboard", "evdev", "scipy", "scipy.io", "scipy.io.wavfile",
    ):
        _install_stub(dotted)


_stub_missing_optional_modules()


@pytest.fixture(scope="session")
def tmp_cache_dir(tmp_path_factory):
    d = tmp_path_factory.mktemp("fg_ai_atc_cache")
    return d


def _cfg_with(**overrides: Any) -> SimpleNamespace:
    """Build a SimpleNamespace cfg mimicking config.AppConfig with sensible defaults."""
    cfg = SimpleNamespace(
        cache_dir=Path(tempfile.mkdtemp(prefix="fg_ai_atc_")),
        groq_api_key="test-groq-key",
        pilot=SimpleNamespace(callsign="4XCHV", aircraft="Cessna 172"),
        flightgear=SimpleNamespace(
            http_url="http://127.0.0.1:8080/json",
            host="127.0.0.1",
            telnet_port=5401,
            udp_in=5501,
            udp_out=5502,
            timeout=3.0,
            freq_tolerance=0.015,
            default_dep_freq="121.3",
            scenery_paths=[],
        ),
        audio=SimpleNamespace(
            ptt_key="ctrl_r",
            sample_rate=16000,
            voice="en-US-ChristopherNeural",
            rate="+10%",
            min_rms=0.004,
            min_duration=0.4,
            input_device=None,
            atis_pause=3.5,
        ),
        models=SimpleNamespace(
            stt="whisper-large-v3-turbo",
            stt_cleanup="qwen/qwen3.8-27b",
            llm=["openai/gpt-oss-20b", "qwen/qwen3.8-27b"],
            temperature=0.2,
        ),
        traffic=SimpleNamespace(
            enabled=True,
            max_aircraft=4,
            spawn_interval_sec=75.0,
            min_spawn_clearance_m=65.0,
            arrival_probability=0.5,
            update_hz=10.0,
            taxi_speed_kts=20.0,
            takeoff_roll_sec=18.0,
            climb_speed_kts=145.0,
            despawn_dist_nm=12.0,
            final_approach_nm=6.0,
            final_glide_slope_deg=3.0,
            approach_speed_kts=135.0,
            touchdown_speed_kts=65.0,
            runway_vacate_speed_kts=18.0,
            runway_clear_buffer_nm=2.5,
            accel_kts_per_sec=4.5,
            turn_rate_deg_sec=18.0,
            waypoint_capture_nm=0.012,
            speech_words_per_sec=2.6,
            min_join_remaining_sec=0.6,
            mic_release_pause_sec=0.4,
            callsigns=[],
            ai_voices=[],
            ai_models=[],
        ),
        debug=SimpleNamespace(bypass_radio=False, default_airport=""),
        network=SimpleNamespace(overpass_mirrors=["https://example.invalid/api/interpreter"]),
    )
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


@pytest.fixture
def cfg(monkeypatch):
    """Per-test config with deterministic defaults and no network."""
    c = _cfg_with()
    monkeypatch.setattr(sys.modules.get("config"), "cfg", c, raising=False)
    return c


@pytest.fixture
def mock_config_module(monkeypatch):
    """Patch `config.cfg` in every already-imported module that holds a reference to it.

    Some modules do `from config import cfg` at import time, binding the object directly.
    Replacing sys.modules["config"].cfg alone won't update those bindings, so we patch the
    module attributes too.
    """
    c = _cfg_with()
    import config as config_module
    monkeypatch.setattr(config_module, "cfg", c)
    for mod_name, mod in list(sys.modules.items()):
        if mod is None:
            continue
        if hasattr(mod, "cfg") and mod.cfg is getattr(config_module, "cfg", None):
            try:
                monkeypatch.setattr(mod, "cfg", c)
            except Exception:
                pass
    return c


@pytest.fixture
def sample_graph():
    """A tiny deterministic taxi graph shaped like the one taxi_router / airfield consume."""
    return {
        "nodes": {
            "A": (0.000000, 0.000000),
            "B": (0.000001, 0.000000),
            "C": (0.000001, 0.000001),
            "D": (0.000000, 0.000001),
        },
        "edges": [
            ["A", "B", "T1", False, False],
            ["B", "C", "T2", False, False],
            ["D", "A", "T3", False, False],
        ],
        "aprons": [
            {"lat": 0.0, "lon": 0.0, "name": "APRON 1", "size": 4},
        ],
        "parking": [
            {"name": "GATE 1", "apron": "APRON 1", "lat": 0.0, "lon": 0.0, "heading": None, "node_id": "A"},
        ],
        "holding_points": [],
    }


@pytest.fixture
def sample_runways():
    return [
        {"id": "09", "heading": 90.0, "lat": 0.0, "lon": 0.0, "length_m": 2000.0, "displaced_threshold_m": 0.0},
        {"id": "27", "heading": 270.0, "lat": 0.0, "lon": 0.0, "length_m": 2000.0, "displaced_threshold_m": 0.0},
    ]


@pytest.fixture
def make_ctx():
    """Factory for AircraftContext-like SimpleNamespace used by prompt/state tests."""
    def _make(tuned_role="GND", *, on_ground=True, wind_kts=8, wind_dir=180, lat=0.001, lon=0.001,
              heading=0.0, groundspeed=0.0, alt_msl=3782, cruise_alt=12000, airport="TEST",
              airport_name="Test International", is_towered=True, facilities=None,
              runways=None, circuit_alt=4800, vfr_cruise_alt=6500, dist_to_airport_nm=0.5,
              ground_elev=None, callsign="Four X Charlie Hotel Victor", traffic_summary=""):
        if facilities is None:
            facilities = {"GND": 121.9, "TWR": 118.1, "APP": 124.3, "ATIS": 126.2}
        if runways is None:
            runways = [{"id": "17", "heading": 170.0, "lat": lat - 0.02, "lon": lon},
                       {"id": "35", "heading": 350.0, "lat": lat + 0.02, "lon": lon}]
        sim = SimpleNamespace(
            on_ground=on_ground,
            wind_kts=wind_kts,
            wind_dir=wind_dir,
            lat=lat,
            lon=lon,
            heading=heading,
            groundspeed=groundspeed,
            alt_msl=alt_msl,
            cruise_alt=cruise_alt,
            com1=121.9,
            radio_powered=True,
            fg_connected=True,
            ground_elev=ground_elev,
        )
        return SimpleNamespace(
            sim=sim,
            phonetic_callsign=callsign,
            airport_icao=airport,
            airport_name=airport_name,
            is_towered=is_towered,
            facilities=facilities,
            runways=runways,
            dist_to_airport_nm=dist_to_airport_nm,
            circuit_alt=circuit_alt,
            vfr_cruise_alt=vfr_cruise_alt,
            tuned_role=tuned_role,
            traffic_summary=traffic_summary,
        )
    return _make


@pytest.fixture
def make_state():
    """Factory for ATCState-like SimpleNamespace used by prompt/state tests."""
    def _make(*, active_rwy="17", identified=True, atis_verified=True, squawk_assigned=True,
              squawk="4512", altitude=None, pattern_dir="left", taxi_cleared=False,
              takeoff_cleared=False, taxi_in_cleared=False, landing_cleared=False,
              has_departed=False, clearance_type=None, atis_verified_flag=None):
        assigned = {
            "squawk": squawk if squawk_assigned else None,
            "altitude": altitude,
            "destination": None,
            "runway": active_rwy,
            "runway_obj": {"id": active_rwy, "heading": 170.0, "lat": 0.0, "lon": 0.0},
            "pattern_dir": pattern_dir,
        }
        return SimpleNamespace(
            identified=identified,
            atis_verified=atis_verified,
            squawk_assigned=squawk_assigned,
            clearance_type=clearance_type,
            taxi_cleared=taxi_cleared,
            takeoff_cleared=takeoff_cleared,
            taxi_in_cleared=taxi_in_cleared,
            landing_cleared=landing_cleared,
            has_departed=has_departed,
            current_airport="TEST",
            assigned=assigned,
        )
    return _make
