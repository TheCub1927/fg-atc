import sys
from types import SimpleNamespace

# 1. Mock 'flightgear.models' and 'config' before importing prompts
sys.modules["flightgear"] = SimpleNamespace()
sys.modules["flightgear.models"] = SimpleNamespace(AircraftContext=object)
sys.modules["config"] = SimpleNamespace(
    cfg=SimpleNamespace(flightgear=SimpleNamespace(default_dep_freq="124.300"))
)

import prompts


def make_mock_ctx(tuned_role="GND"):
    return SimpleNamespace(
        airport_name="Entebbe International",
        airport_icao="HUEN",
        tuned_role=tuned_role,
        phonetic_callsign="Five X-ray Juliet Alpha Bravo",
        circuit_alt=4800,
        is_towered=True,
        vfr_cruise_alt=6500,
        dist_to_airport_nm=0.5,
        runways=[{"id": "17"}, {"id": "35"}, {"id": "12"}, {"id": "30"}],
        facilities={"GND": 121.9, "TWR": 118.1, "APP": 124.3, "ATIS": 126.2},
        sim=SimpleNamespace(wind_kts=8, wind_dir=180, alt_msl=3782, cruise_alt=12000),
    )


def make_mock_state(active_rwy="17", has_departed=False):
    return SimpleNamespace(
        identified=True,
        atis_verified=True,
        squawk_assigned=True,
        clearance_type="VFR_OUTBOUND",
        taxi_cleared=False,
        takeoff_cleared=False,
        taxi_in_cleared=False,
        landing_cleared=False,
        has_departed=has_departed,
        current_airport="HUEN",
        assigned={"runway": active_rwy, "pattern_dir": "left", "altitude": 6500, "squawk": "4512"},
    )


# 1. Verify route phrase formatting for HOLD SHORT and CROSS RWY
print("=== 1. Route Phrase Formatting ===")
print("Hold at different point:", prompts._format_route_phrase(["D", "HOLD SHORT RWY 17 AT A4"]))
print("Hold merged with twy:", prompts._format_route_phrase(["J1", "HOLD SHORT RWY 30 AT J3"]))
print("Intermediate crossing:", prompts._format_route_phrase(["A3", "HOLD SHORT RWY 12/30 AT A3"]))
print("Multi-segment cross:", prompts._format_route_phrase(["A3", "CROSS RWY 12/30", "D"]))

# 2. Verify Ground prompt when route has an intermediate runway hold-short
print("\n=== 2. Ground Prompt (Intermediate Hold Short) ===")
gnd_prompt = prompts.prompt_ground(
    ctx=make_mock_ctx("GND"),
    state=make_mock_state(active_rwy="17"),
    pending_squawk="4512",
    spoken_squawk="four five one two",
    taxi_out=["A3", "HOLD SHORT RWY 12/30 AT A3"],
    taxi_in=[],
)
for line in gnd_prompt.splitlines():
    if "Taxi Route" in line or "1. TAXI_OUT" in line or "contact Entebbe Tower" in line or "2B. RUNWAY_CROSSING" in line:
        print(" ", line.strip())

# 3. Verify Tower prompt has RUNWAY_CROSSING authority
print("\n=== 3. Tower Prompt (Runway Crossing Authority) ===")
twr_prompt = prompts.prompt_ground(
    ctx=make_mock_ctx("TWR"),
    state=make_mock_state(active_rwy="17"),
    pending_squawk="4512",
    spoken_squawk="four five one two",
    taxi_out=["A3", "HOLD SHORT RWY 12/30 AT A3"],
    taxi_in=[],
)
for line in twr_prompt.splitlines():
    if "2B. RUNWAY_CROSSING" in line or "cross Runway" in line or "NEVER send a pilot" in line:
        print(" ", line.strip())
