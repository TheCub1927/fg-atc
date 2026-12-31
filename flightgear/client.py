import json
import socket
import threading
import time

from config import cfg
from flightgear.models import SimTelemetry

ICAO_ALPHABET = {
    "A": "Alpha", "B": "Bravo", "C": "Charlie", "D": "Delta", "E": "Echo",
    "F": "Foxtrot", "G": "Golf", "H": "Hotel", "I": "India", "J": "Juliett",
    "K": "Kilo", "L": "Lima", "M": "Mike", "N": "November", "O": "Oscar",
    "P": "Papa", "Q": "Quebec", "R": "Romeo", "S": "Sierra", "T": "Tango",
    "U": "Uniform", "V": "Victor", "W": "Whiskey", "X": "X-Ray", "Y": "Yankee",
    "Z": "Zulu", "0": "Zero", "1": "One", "2": "Two", "3": "Three",
    "4": "Four", "5": "Five", "6": "Six", "7": "Seven", "8": "Eight", "9": "Niner",
}

AIRLINE_NAMES_DEFAULT = {
    "UGD": "Crested", "ETH": "Ethiopian", "KQA": "Kenya", "RWD": "Rwandair",
    "KLM": "KLM", "BAW": "Speedbird", "AFR": "Airfrans", "DLH": "Lufthansa",
    "BEL": "Beeline", "SWR": "Swiss", "FIN": "Finnair", "LOT": "LOT",
    "LGL": "Luxair", "RJA": "Jordanian", "SBI": "Siberian Airlines",
    "ROT": "Tarom", "BCS": "Eurotrans", "TSC": "Transat", "AAL": "American",
    "UAL": "United", "DAL": "Delta", "UPS": "UPS", "FDX": "FedEx",
    "CFG": "Condor", "EXS": "Channex", "ICE": "Iceair", "CCA": "Air China",
    "KZR": "Astanaline", "AHY": "Azal", "UZB": "Uzbek", "TUA": "Turkmenistan",
}

def _add_entry(names: dict[str, str], icao, telephony) -> None:
    if isinstance(icao, str) and isinstance(telephony, str):
        names[icao.strip().upper()] = telephony.strip()

def _load_airline_names() -> dict[str, str]:
    names = dict(AIRLINE_NAMES_DEFAULT)

    # 1) Broad country/region table: { "AG": [["SOL","SOLOMON"], ...], ... }
    country_path = cfg.base_dir / "icao_country_airlines.json"
    if country_path.is_file():
        try:
            country_data = json.loads(country_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            country_data = {}
        for entries in country_data.values():
            if isinstance(entries, list):
                for entry in entries:
                    if isinstance(entry, (list, tuple)) and len(entry) >= 2:
                        _add_entry(names, entry[0], entry[1])

    # 2) FG liveries: { "-AirFrance": ["AFR","AIRFRANS"], ... }
    #    Loaded second so FG-specific telephony overrides the country table.
    liveries_path = cfg.base_dir / "liveries.json"
    if liveries_path.is_file():
        try:
            liveries_data = json.loads(liveries_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            liveries_data = {}
        for entry in liveries_data.values():
            if isinstance(entry, (list, tuple)) and len(entry) >= 2:
                _add_entry(names, entry[0], entry[1])

    return names

AIRLINE_NAMES = _load_airline_names()

def callsign_to_phonetic(raw_cs: str) -> str:
    cleaned = "".join(ch for ch in raw_cs.upper() if ch.isalnum())
    name, number = AIRLINE_NAMES.get(cleaned[:3]), cleaned[3:]
    if name and number[:1].isdigit():
        return f"{name} {' '.join(ICAO_ALPHABET.get(ch, ch) for ch in number)}"
    return " ".join(ICAO_ALPHABET.get(ch, ch) for ch in cleaned)

class FGTelemetryReceiver:
    def __init__(self):
        self.latest_packet = None
        self.last_rx_time = 0.0
        self._lock = threading.Lock()
        threading.Thread(target=self._listen_loop, daemon=True).start()

    def _listen_loop(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((cfg.flightgear.host, cfg.flightgear.udp_in))
        while True:
            try:
                data, _ = sock.recvfrom(2048)
                line = data.decode("utf-8", errors="ignore").strip()
                parts = line.split("|")
                if len(parts) >= 16:
                    with self._lock:
                        self.latest_packet = parts
                        self.last_rx_time = time.time()
            except Exception:
                time.sleep(0.1)

    def get_snapshot(self):
        with self._lock:
            is_live = (time.time() - self.last_rx_time) < cfg.flightgear.timeout and self.latest_packet is not None
            return is_live, list(self.latest_packet) if self.latest_packet else None


_receiver: FGTelemetryReceiver | None = None
_receiver_lock = threading.Lock()


def get_receiver() -> FGTelemetryReceiver:
    global _receiver
    if _receiver is None:
        with _receiver_lock:
            if _receiver is None:
                _receiver = FGTelemetryReceiver()
    return _receiver


_out_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
_was_connected = True
_hb_counter = 0
_metar_debug_logged = False
_surface_wind: tuple[int, int] | None = None


def send_fg_atc_text(text: str = "", test_ptt: bool = False, ai_cmd: str = "") -> None:
    global _hb_counter
    _hb_counter += 2
    clean_text = text.replace("|", " ").replace("\n", " ").strip()
    clean_ai = ai_cmd.replace("|", " ").replace("\n", " ").strip()
    payload = f"{clean_text}|{_hb_counter}|{1 if test_ptt else 0}|{clean_ai}\n".encode()
    _out_sock.sendto(payload, (cfg.flightgear.host, cfg.flightgear.udp_out))


def get_sim_telemetry() -> SimTelemetry:
    global _was_connected
    fg_connected, p = get_receiver().get_snapshot()

    if not fg_connected or not p:
        if _was_connected:
            print(f"[FG WARNING] Waiting for FlightGear UDP stream on port {cfg.flightgear.udp_in}...")
            _was_connected = False
        return SimTelemetry(fg_connected=False)

    if not _was_connected:
        print("[FG INFO] Connected to FlightGear UDP stream.")
        _was_connected = True

    # Debug: log once if metar field is empty despite connected stream
    global _metar_debug_logged
    metar_val = p[16].strip() if len(p) > 16 else ""
    if not metar_val and not _metar_debug_logged:
        _metar_debug_logged = True
        print(
            f"[FG DEBUG] Packet has {len(p)} fields but metar (index 16) is empty. "
            f"Ensure Protocol/ai-atc.xml is loaded and /environment/metar/data is populated in FlightGear."
        )

    # The controller, ATIS and runway choice all quote the surface wind. The sim reports the wind
    # where the aircraft is, so keep the last low-level reading while the user is up high.
    global _surface_wind
    low = p[6] == "1" or float(p[2]) - float(p[3]) < 1500.0
    if low or _surface_wind is None:
        _surface_wind = (int(float(p[7])), int(float(p[8])))

    return SimTelemetry(
        fg_connected=True,
        lat=float(p[0]),
        lon=float(p[1]),
        alt_msl=float(p[2]),
        ground_elev=float(p[3]),
        heading=float(p[4]),
        groundspeed=float(p[5]),
        on_ground=(p[6] == "1"),
        wind_dir=_surface_wind[0],
        wind_kts=_surface_wind[1],
        com1=round(float(p[9]), 3),
        radio_powered=(p[10] == "1"),
        raw_callsign=p[12].strip() or cfg.pilot.callsign,
        aircraft_type=p[13].strip() or cfg.pilot.aircraft,
        destination=p[14].strip(),
        metar=metar_val,
    )
