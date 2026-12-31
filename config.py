import os
import sys
import tomllib
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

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
    scenery_paths: list[str] = field(default_factory=list)


@dataclass
class AudioConfig:
    ptt_key: str = "ctrl_r"
    sample_rate: int = 16000
    voice: str = "en-US-ChristopherNeural"
    rate: str = "+10%"
    slow_rate: str = "-10%"      # used for "say again"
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
    exclude_models: list[str] = field(default_factory=lambda: ["balloon", "generic", "pushback"])
    ai_models: list[str] = field(default_factory=list)

@dataclass
class VoiceConfig:
    pool: list[str] = field(default_factory=lambda: [
        "en-GB-RyanNeural",
        "en-US-JennyNeural",
        "en-AU-WilliamNeural",
        "en-CA-LiamNeural",
        "en-IE-ConnorNeural",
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
    base_dir: Path = BASE_DIR
    models: ModelsConfig = field(default_factory=ModelsConfig)
    flightgear: FlightGearConfig = field(default_factory=FlightGearConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    traffic: TrafficConfig = field(default_factory=TrafficConfig)
    debug: DebugConfig = field(default_factory=DebugConfig)
    network: NetworkConfig = field(default_factory=NetworkConfig)
    voices: VoiceConfig = field(default_factory=VoiceConfig)

NON_MODEL_SUFFIXES = (
    "-set.xml", "-sound.xml", "-anim.xml", "-yasim.xml", "-jsbsim.xml",
    "-submodels.xml", "-splash.xml", "-effects.xml", "-lights.xml",
)

def find_fg_root(configured: str = "") -> Path | None:
    candidates = [
        configured,
        os.getenv("FG_ROOT", ""),
        "/usr/share/flightgear/data",
        "/usr/share/games/flightgear",
        "/usr/local/share/flightgear/data",
        "/opt/flightgear/share/flightgear/data",
        str(Path.home() / ".fgfs" / "fgdata"),
    ]
    for raw in candidates:
        if raw:
            p = Path(raw).expanduser()
            if (p / "AI" / "Aircraft").is_dir():
                return p
    return None

def _is_valid_ai_model(xml_path: Path) -> bool:
    name = xml_path.name.lower()
    if not name.endswith(".xml") or name.endswith(NON_MODEL_SUFFIXES):
        return False
    try:
        head = xml_path.read_text(encoding="utf-8", errors="ignore")[:4096]
        if "<PropertyList" not in head:
            return False
        root = ET.fromstring(xml_path.read_bytes())
        return any(
            tag.text and tag.text.strip().lower().endswith(
                (".ac", ".osg", ".osgb", ".glb", ".gltf", ".xml")
            )
            for tag in root.findall(".//path")
        )
    except Exception:
        return False

def resolve_ai_models(fg_root: Path | None, exclude_folders: list[str]) -> list[str]:
    """Scan FG_ROOT/AI/Aircraft (maxdepth 2), skipping excluded folders, returning FG-relative paths."""
    if not fg_root:
        return []
    ai_dir = fg_root / "AI" / "Aircraft"
    if not ai_dir.is_dir():
        return []

    excluded = {name.strip().lower() for name in exclude_folders if name.strip()}
    models: list[str] = []

    for type_dir in sorted(ai_dir.iterdir()):
        if not type_dir.is_dir() or type_dir.name.lower() in excluded:
            continue
        # maxdepth 2 relative to AI/Aircraft -> files directly inside AI/Aircraft/<type>/
        for xml in sorted(type_dir.glob("*.xml")):
            if _is_valid_ai_model(xml):
                models.append(xml.relative_to(fg_root).as_posix())

    return models

def load_config(path: Path = CONFIG_PATH) -> AppConfig:
    if not path.exists():
        return AppConfig()
    with path.open("rb") as f:
        data = tomllib.load(f)
    traffic = TrafficConfig(**data.get("traffic", {}))
    if not traffic.ai_models:
        traffic.ai_models = resolve_ai_models(find_fg_root(), traffic.exclude_models)
    return AppConfig(
        pilot=PilotConfig(**data.get("pilot", {})),
        models=ModelsConfig(**data.get("models", {})),
        flightgear=FlightGearConfig(**data.get("flightgear", {})),
        audio=AudioConfig(**data.get("audio", {})),
        traffic=traffic,
        debug=DebugConfig(**data.get("debug", {})),
        network=NetworkConfig(**data.get("network", {})),
        voices=VoiceConfig(**data.get("voices", {})),
    )


cfg = load_config()
