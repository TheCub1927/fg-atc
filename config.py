from dataclasses import dataclass, field
import os
from pathlib import Path
import sys
import tomllib

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.toml"


def default_cache_dir() -> Path:
    if sys.platform == "win32":
        root = Path(os.getenv("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Caches"
    else:
        root = os.getenv("XDG_CACHE_HOME", Path.home() / ".cache")
    cache = Path(root) / "fg-ai-atc"
    cache.mkdir(parents=True, exist_ok=True)
    return cache


@dataclass
class PilotConfig:
    callsign: str = "4XCHV"
    aircraft: str = "Cessna 172"


@dataclass
class FlightGearConfig:
    http_url: str = "http://127.0.0.1:8080/json"
    host: str = "localhost"
    telnet_port: int = 5401
    udp_in: int = 5501
    udp_out: int = 5502
    timeout: float = 3.0
    freq_tolerance: float = 0.015  # MHz
    default_dep_freq: str = "121.3"
    scenery_paths: list[str] = field(default_factory=lambda: [])


@dataclass
class AudioConfig:
    ptt_key: str = "ctrl_r"
    sample_rate: int = 16000
    voice: str = "en-US-ChristopherNeural"
    rate: str = "+10%"
    min_rms: float = 0.004
    min_duration: float = 0.4
    input_device: int | str | None = None
    atis_pause: float = 3.5


@dataclass
class ModelsConfig:
    stt: str = "whisper-large-v3-turbo"
    stt_cleanup: str = "qwen/qwen3.8-27b"
    llm: list[str] = field(default_factory=lambda: [
        "openai/gpt-oss-20b",
        "qwen/qwen3.8-27b",
        "openai/gpt-oss-120b",
    ])
    temperature: float = 0.2


@dataclass
class NetworkConfig:
    overpass_mirrors: list[str] = field(default_factory=lambda: [
        "https://overpass-api.de/api/interpreter",
        "https://overpass.kumi.systems/api/interpreter",
        "https://ovp.dresel.systems/api-af/interpreter",
    ])

@dataclass
class TrafficConfig:
    enabled: bool = True
    max_aircraft: int = 4
    spawn_interval_sec: float = 75.0
    min_spawn_clearance_m: float = 65.0
    arrival_probability: float = 0.5
    update_hz: float = 10.0
    taxi_speed_kts: float = 20.0
    takeoff_roll_sec: float = 18.0
    climb_speed_kts: float = 145.0
    despawn_dist_nm: float = 12.0
    final_approach_nm: float = 6.0
    final_glide_slope_deg: float = 3.0
    approach_speed_kts: float = 135.0
    touchdown_speed_kts: float = 65.0
    runway_vacate_speed_kts: float = 18.0
    runway_clear_buffer_nm: float = 2.5
    accel_kts_per_sec: float = 4.5
    turn_rate_deg_sec: float = 18.0
    waypoint_capture_nm: float = 0.012
    speech_words_per_sec: float = 2.6
    min_join_remaining_sec: float = 0.6
    mic_release_pause_sec: float = 0.4
    callsigns: list[str] = field(default_factory=lambda: [
        "UGD402", "5X-ABC", "ETH815", "KQA410", "5X-FLY", "RWD204", "5X-SKY"
    ])
    ai_voices: list[str] = field(default_factory=lambda: [
        "en-GB-RyanNeural",
        "en-US-JennyNeural",
        "en-AU-WilliamNeural",
        "en-CA-LiamNeural",
        "en-IE-ConnorNeural",
    ])
    ai_models: list[str] = field(default_factory=lambda: [
        "Aircraft/c172p/Models/c172p.xml",
        "Aircraft/737-800/Models/738.xml",
        "Aircraft/A320-family/Models/A320-200-CFM.xml",
    ])


@dataclass
class DebugConfig:
    bypass_radio: bool = False
    default_airport: str = ""


@dataclass
class AppConfig:
    groq_api_key: str = field(default_factory=lambda: os.getenv("GROQ_API_KEY", ""))
    pilot: PilotConfig = field(default_factory=PilotConfig)
    cache_dir: Path = field(default_factory=default_cache_dir)
    models: ModelsConfig = field(default_factory=ModelsConfig)
    flightgear: FlightGearConfig = field(default_factory=FlightGearConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    traffic: TrafficConfig = field(default_factory=TrafficConfig)
    debug: DebugConfig = field(default_factory=DebugConfig)
    network: NetworkConfig = field(default_factory=NetworkConfig)


def load_config(path: Path = CONFIG_PATH) -> AppConfig:
    if not path.exists():
        return AppConfig()
    with path.open("rb") as f:
        data = tomllib.load(f)
    return AppConfig(
        pilot=PilotConfig(**data.get("pilot", {})),
        models=ModelsConfig(**data.get("models", {})),
        flightgear=FlightGearConfig(**data.get("flightgear", {})),
        audio=AudioConfig(**data.get("audio", {})),
        traffic=TrafficConfig(**data.get("traffic", {})),
        debug=DebugConfig(**data.get("debug", {})),
        network=NetworkConfig(**data.get("network", {})),
    )


cfg = load_config()
