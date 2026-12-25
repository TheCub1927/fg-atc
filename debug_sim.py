import copy
from airports.database import get_airport_info
from atc_engine.brain import process_transmission, state
from flightgear.client import callsign_to_phonetic


def _build_mock_ctx(icao: str = "HUEN", role: str = "TWR", callsign: str = "4XCHV") -> dict:
    apt = get_airport_info(icao)
    ground_elev = float(apt.get("elevation_ft", 3782.0))
    circuit_alt = int(round((ground_elev + 1000) / 100.0) * 100)
    vfr_cruise_alt = int(round((ground_elev + 2700) / 1000.0) * 1000 + 500)
    rwys = apt.get("runways", [])
    lat = rwys[0]["lat"] if rwys and "lat" in rwys[0] else 0.042
    lon = rwys[0]["lon"] if rwys and "lon" in rwys[0] else 32.443

    return {
        "fg_connected": True,
        "lat": lat,
        "lon": lon,
        "alt_msl": ground_elev,
        "heading": 170.0,
        "groundspeed": 0.0,
        "dist_to_airport_nm": 0.2,
        "raw_callsign": callsign,
        "phonetic_callsign": callsign_to_phonetic(callsign),
        "aircraft_type": "Cessna 172",
        "airport_icao": icao.upper(),
        "airport_name": apt.get("name", icao.upper()),
        "is_towered": apt.get("is_towered", True),
        "facilities": apt.get("frequencies", {}),
        "runways": rwys,
        "wind_dir": 210,
        "wind_kts": 7,
        "com1": 118.1,
        "radio_powered": True,
        "tuned_role": role.upper(),
        "destination": "",
        "cruise_alt": 6500,
        "vfr_cruise_alt": vfr_cruise_alt,
        "circuit_alt": circuit_alt,
        "on_ground": True,
    }


def _print_state():
    print(
        f"  [STATE] apt={state.current_airport} | id={state.identified} | "
        f"type={state.clearance_type} | rwy={state.assigned['runway']} ({state.assigned['pattern_dir']}) | "
        f"sqk={state.assigned['squawk']} | taxi_out={state.taxi_cleared} | "
        f"takeoff={state.takeoff_cleared} | departed={state.has_departed} | "
        f"land={state.landing_cleared} | taxi_in={state.taxi_in_cleared}"
    )


def _send(text: str, ctx: dict):
    print(f"[PILOT]: {text}")
    reply = process_transmission(text, copy.deepcopy(ctx))
    if reply:
        print(f"[ATC]  : {reply}")
    else:
        print("[ATC]  : (Radio silence — readback correct)")
    _print_state()
    print()


def _reset_all(icao: str = "HUEN", role: str = "TWR"):
    state.__init__()
    return _build_mock_ctx(icao=icao, role=role)


def run_preset_circuit(icao: str = "HUEN"):
    print(f"\n=== RUNNING AUTOMATED CIRCUIT TEST AT {icao.upper()} ===\n")
    ctx = _reset_all(icao=icao, role="TWR")

    # 1. Forgotten callsign on first contact
    _send("Tower, good evening.", ctx)

    # 2. Proper first contact + closed traffic request
    _send("Tower, Four X-Ray Charlie Hotel Victor, with Information Tango, request closed traffic.", ctx)

    # 3. Readback clearance (should be silent)
    sqk = state.assigned["squawk"] or "2403"
    alt = state.assigned["altitude"] or ctx["circuit_alt"]
    _send(f"Closed traffic, maintain {alt} feet, squawk {sqk}, Four X-Ray Charlie Hotel Victor.", ctx)

    # 4. Taxi request + readback
    _send("Four X-Ray Charlie Hotel Victor, ready for taxi.", ctx)
    rwy = state.assigned["runway"]
    _send(f"Taxi to holding point Runway {rwy}, Four X-Ray Charlie Hotel Victor.", ctx)

    # 5. Takeoff clearance + readback
    _send(f"Four X-Ray Charlie Hotel Victor, holding short Runway {rwy}, ready for departure.", ctx)
    _send(f"Cleared for takeoff Runway {rwy}, wilco, Four X-Ray Charlie Hotel Victor.", ctx)

    # 6. Simulate liftoff into pattern
    ctx["on_ground"] = False
    ctx["groundspeed"] = 75.0
    ctx["alt_msl"] = ctx["circuit_alt"]
    ctx["dist_to_airport_nm"] = 1.8

    # 7. Downwind report + acknowledgment
    pdir = state.assigned["pattern_dir"]
    _send(f"Four X-Ray Charlie Hotel Victor, {pdir} downwind Runway {rwy}, full stop.", ctx)
    _send("Wilco.", ctx)

    # 8. Final report + landing clearance + readback
    _send(f"Four X-Ray Charlie Hotel Victor, on final Runway {rwy}.", ctx)
    _send(f"Cleared to land Runway {rwy}, Four X-Ray Charlie Hotel Victor.", ctx)

    # 9. Simulate touchdown & rollout
    ctx["on_ground"] = True
    ctx["groundspeed"] = 15.0
    ctx["dist_to_airport_nm"] = 0.3

    # 10. Vacated runway + taxi-in readback
    _send(f"Four X-Ray Charlie Hotel Victor, clear of Runway {rwy}.", ctx)
    _send("Taxi to the apron, Four X-Ray Charlie Hotel Victor.", ctx)


def interactive_cli():
    ctx = _reset_all("HUEN", "TWR")
    print("=== FlightGear AI ATC — Offline Text Debug Harness ===")
    print("Type any pilot radio call and press Enter, or use commands:")
    print("  /apt <ICAO>      - Switch airport (e.g. /apt HUSO or /apt HUEN)")
    print("  /role <ROLE>     - Switch tuned facility (GND, TWR, APP)")
    print("  /air [alt] [nm]  - Put aircraft airborne (e.g. /air 4800 2.5)")
    print("  /gnd             - Put aircraft on the ground (speed 0 kt)")
    print("  /wind <dir> <kt> - Set wind (e.g. /wind 050 12)")
    print("  /preset [ICAO]   - Run full automated circuit test end-to-end")
    print("  /state           - Print current ATCState checkboxes")
    print("  /reset           - Reset ATCState for a fresh flight")
    print("  /quit            - Exit\n")
    _print_state()

    while True:
        try:
            line = input("\n[YOU] > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting debug harness.")
            break

        if not line:
            continue
        if line in ("/quit", "/exit"):
            break
        if line == "/state":
            _print_state()
            continue
        if line == "/reset":
            ctx = _reset_all(ctx["airport_icao"], ctx["tuned_role"])
            print("State reset.")
            _print_state()
            continue
        if line.startswith("/apt "):
            icao = line.split(maxsplit=1)[1].strip().upper()
            ctx = _reset_all(icao, ctx["tuned_role"])
            print(f"Switched to {ctx['airport_name']} ({icao}) | Runways: {[r['id'] for r in ctx['runways']]}")
            _print_state()
            continue
        if line.startswith("/role "):
            role = line.split(maxsplit=1)[1].strip().upper()
            ctx["tuned_role"] = role
            print(f"Tuned role set to {role}")
            continue
        if line.startswith("/air"):
            parts = line.split()
            alt = float(parts[1]) if len(parts) > 1 else float(ctx["circuit_alt"])
            nm = float(parts[2]) if len(parts) > 2 else 2.0
            ctx["on_ground"] = False
            ctx["groundspeed"] = 80.0
            ctx["alt_msl"] = alt
            ctx["dist_to_airport_nm"] = nm
            print(f"Aircraft AIRBORNE at {int(alt)} ft MSL, {nm} NM out.")
            continue
        if line == "/gnd":
            ctx["on_ground"] = True
            ctx["groundspeed"] = 0.0
            ctx["dist_to_airport_nm"] = 0.2
            print("Aircraft ON GROUND (0 kt).")
            continue
        if line.startswith("/wind "):
            parts = line.split()
            if len(parts) >= 3:
                ctx["wind_dir"] = int(parts[1])
                ctx["wind_kts"] = int(parts[2])
                print(f"Wind set to {ctx['wind_dir']:03d} at {ctx['wind_kts']} kt.")
            continue
        if line.startswith("/preset"):
            parts = line.split()
            icao = parts[1].upper() if len(parts) > 1 else ctx["airport_icao"]
            run_preset_circuit(icao)
            ctx = _build_mock_ctx(icao=icao, role="TWR")
            continue

        _send(line, ctx)


if __name__ == "__main__":
    interactive_cli()
