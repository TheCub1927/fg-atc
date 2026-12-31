from config import cfg
from flightgear.models import AircraftContext


def resolve_tuned_station(ctx: AircraftContext, quiet: bool = True) -> tuple[bool, str, float]:
    """
    Checks if COM1 is powered and tuned to a valid facility at the nearest airport.
    Returns: (is_connected, facility_role, tuned_mhz)
    """
    if cfg.debug.bypass_radio:
        return True, ctx.active_facility or "TWR", ctx.sim.com1

    if not ctx.sim.fg_connected:
        return False, "OFFLINE", 0.0

    if not ctx.sim.radio_powered:
        if not quiet:
            print("[RADIO SILENT] Avionics/COM1 unpowered.")
        return False, "UNPOWERED", 0.0

    tuned = float(ctx.sim.com1)
    facilities = ctx.facilities

    # Match within frequency tolerance
    for role, freq in facilities.items():
        if abs(tuned - float(freq)) <= cfg.flightgear.freq_tolerance:
            return True, role, tuned

    if not quiet: print(f"[RADIO SILENT] COM1 ({tuned:.3f} MHz) does not match {ctx.airport_icao} frequencies: {facilities}")
    return False, "WRONG_FREQ", tuned
