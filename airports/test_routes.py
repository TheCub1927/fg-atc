import os
import sys
from types import SimpleNamespace

# 1. Mock 'config.cfg' before importing taxi_router
sys.modules["config"] = SimpleNamespace(
    cfg=SimpleNamespace(cache_dir=os.path.dirname(os.path.abspath(__file__)))
)

import taxi_router

# Coordinates pulled directly from your HUEN.geojson
GATE_7 = (0.045329, 32.441947)
GATE_51 = (0.031343, 32.443551)
GATE_2_APRON2 = (0.044171, 32.454538)

RWY_17_THRESH = {"id": "17", "lat": 0.055554, "lon": 32.436211}
RWY_35_THRESH = {"id": "35", "lat": 0.022855, "lon": 32.440764}
RWY_30_THRESH = {"id": "30", "lat": 0.039930, "lon": 32.457103}

# Test 1: Departure from Gate 7 -> Runway 17
print("Gate 7 -> RWY 17:", taxi_router.find_shortest_taxi_route("HUEN", *GATE_7, RWY_17_THRESH))

# Test 2: Departure from Gate 51 -> Runway 35
print("Gate 51 -> RWY 35:", taxi_router.find_shortest_taxi_route("HUEN", *GATE_51, RWY_35_THRESH))

# Test 3: Departure from Apron 2 (Gate 2) -> Runway 30
print("Gate 2 -> RWY 30:", taxi_router.find_shortest_taxi_route("HUEN", *GATE_2_APRON2, RWY_30_THRESH))

# Test 4: Arrival at RWY 35 rollout -> Specific Gate ("Gate 7")
print("RWY 35 -> Gate 7:", taxi_router.find_taxi_to_apron("HUEN", 0.029831, 32.439789, "taxi to gate 7", active_rwy_id="35"))

# Test 5: Arrival at RWY 12 rollout -> General Apron ("Apron 2")
print("RWY 12 -> Apron 2:", taxi_router.find_taxi_to_apron("HUEN", 0.044957, 32.450836, "request taxi to apron 2", active_rwy_id="12"))

