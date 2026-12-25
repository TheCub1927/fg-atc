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
        root = Path(os.getenv("XDG_CACHE_HOME", Path.home() / ".cache"))
    cache = root / "fg-ai-atc"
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
    freq_tolerance: float = 0.015 # MHz
    default_dep_freq: str = "121.3"  # Default departure frequency if no DEP/APP is available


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
        "https://overpass-api.de",
        "https://kumi.systems",
        "https://dresel.systems",
    ])

@dataclass
class DebugConfig:
    bypass_radio: bool = False
    default_airport: str = "HUEN"

@dataclass
class AppConfig:
    groq_api_key: str = field(default_factory=lambda: os.getenv("GROQ_API_KEY", ""))
    pilot: PilotConfig = field(default_factory=PilotConfig)
    cache_dir: Path = field(default_factory=default_cache_dir)
    models: ModelsConfig = field(default_factory=ModelsConfig)
    flightgear: FlightGearConfig = field(default_factory=FlightGearConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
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
        debug=DebugConfig(**data.get("debug", {})),
        network=NetworkConfig(**data.get("network", {})),
    )

cfg = load_config()
