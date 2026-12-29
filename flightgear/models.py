from dataclasses import dataclass, field

@dataclass(frozen=True)
class SimTelemetry:
    """Raw data parsed directly from the FlightGear UDP packet."""
    fg_connected: bool = False
    lat: float = 0.0
    lon: float = 0.0
    alt_msl: float = 3700.0
    ground_elev: float | None = None
    heading: float = 0.0
    groundspeed: float = 0.0
    on_ground: bool = True
    wind_dir: int = 0
    wind_kts: int = 0
    com1: float = 0.0
    radio_powered: bool = True
    raw_callsign: str = "4XCHV"
    aircraft_type: str = "Cessna 172"
    destination: str = ""
    cruise_alt: int = 6000
    metar: str = ""

@dataclass
class AircraftContext:
    """Enriched state combining simulator telemetry with airport and ATC data."""
    sim: SimTelemetry
    phonetic_callsign: str
    airport_icao: str
    airport_name: str
    is_towered: bool
    facilities: dict[str, float] = field(default_factory=dict)
    active_facility: str | None = None
    runways: list[dict] = field(default_factory=list)
    dist_to_airport_nm: float = 0.0
    vfr_cruise_alt: int = 6500
    circuit_alt: int = 1000
    tuned_role: str | None = None  # Set dynamically when a station is resolved
    traffic_summary: str = ""  # Set dynamically by traffic manager
