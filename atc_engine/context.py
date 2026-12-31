from airports.database import find_nearest_airport_icao, get_airport_info
from airports.taxi_router import _haversine_m
from atc_engine.brain import state as atc_state
from config import cfg
from flightgear.client import callsign_to_phonetic, get_sim_telemetry
from flightgear.models import AircraftContext


def build_aircraft_context() -> AircraftContext:
    sim = get_sim_telemetry()

    if sim.fg_connected:
        icao, dist_nm = find_nearest_airport_icao(sim.lat, sim.lon)
    else:
        icao = cfg.debug.default_airport if cfg.debug.bypass_radio else "UNKNOWN"
        dist_nm = 0.0

    # The station the user was handed to wins over the nearest field, once they have tuned it
    station = atc_state.station_icao
    if sim.fg_connected and station and station != icao:
        info = get_airport_info(station)
        if any(abs(sim.com1 - f) <= cfg.flightgear.freq_tolerance for f in info["frequencies"].values()):
            icao = station
            runways = info["runways"]
            if runways:     # the distance has to be to the same field
                lat = sum(r["lat"] for r in runways) / len(runways)
                lon = sum(r["lon"] for r in runways) / len(runways)
                dist_nm = round(_haversine_m(sim.lat, sim.lon, lat, lon) / 1852.0, 1)

    apt_info = get_airport_info(icao)
    ground_elev = sim.ground_elev if sim.ground_elev is not None else float(apt_info["elevation_ft"])

    return AircraftContext(
        sim=sim,
        phonetic_callsign=callsign_to_phonetic(sim.raw_callsign),
        airport_icao=icao,
        airport_name=apt_info["name"],
        is_towered=apt_info["is_towered"],
        facilities=apt_info["frequencies"],
        runways=apt_info["runways"],
        dist_to_airport_nm=dist_nm,
        circuit_alt=int(round((ground_elev + 1000) / 100.0) * 100),
        vfr_cruise_alt=int(round((ground_elev + 2700) / 1000.0) * 1000 + 500),
    )
