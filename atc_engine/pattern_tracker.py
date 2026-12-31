import math

from flightgear.models import AircraftContext


def _angle_diff(a: float, b: float) -> float:
    """Smallest signed difference between two headings (-180 to +180)."""
    return (a - b + 180.0) % 360.0 - 180.0

def detect_circuit_leg(ctx: AircraftContext, assigned_rwy: dict, pattern_dir: str = "left") -> str:
    """Determines current circuit leg (GROUND, UPWIND, CROSSWIND, DOWNWIND, BASE, FINAL) from live UDP."""
    if ctx.sim.on_ground:
        return "GROUND"

    if not assigned_rwy or "heading" not in assigned_rwy:
        return "AIRBORNE"

    rwy_hdg = float(assigned_rwy["heading"])
    ac_hdg = float(ctx.sim.heading)
    diff = _angle_diff(ac_hdg, rwy_hdg)  # + is right of rwy heading, - is left
    abs_diff = abs(diff)

    # Aligned with runway heading
    if abs_diff <= 30.0:
        # Check if we are approaching the threshold or climbing away from it
        if "lat" in assigned_rwy and ctx.dist_to_airport_nm > 0.4:
            # Bearing from aircraft to runway threshold
            dy = assigned_rwy["lat"] - ctx.sim.lat
            dx = (assigned_rwy["lon"] - ctx.sim.lon) * math.cos(math.radians(ctx.sim.lat))
            brg_to_rwy = (math.degrees(math.atan2(dx, dy)) + 360.0) % 360.0
            if abs(_angle_diff(ac_hdg, brg_to_rwy)) <= 35.0:
                return "FINAL"
        return "UPWIND"

    # Opposite runway heading -> Downwind
    if abs_diff >= 145.0:
        return "DOWNWIND"

    # Perpendicular (~90 degrees) -> Crosswind vs Base depending on pattern direction
    if pattern_dir == "left":
        return "CROSSWIND" if diff < 0 else "BASE"
    else:
        return "CROSSWIND" if diff > 0 else "BASE"
