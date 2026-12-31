"""Checks for the fixes. Stubs everything outside the two files under test. Usage: python tests/test_fixes.py"""
import asyncio, importlib.util, pathlib, sys, time
from unittest.mock import MagicMock as M
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import virtual_clock

ROOT = pathlib.Path(__file__).resolve().parents[1]
for n in ("groq atc_engine atc_engine.rules atc_engine.atis atc_engine.discipline atc_engine.prompts atc_engine.runway "
          "atc_engine.state atc_engine.pattern_tracker config flightgear flightgear.models flightgear.client airports "
          "airports.database airports.taxi_router audio audio.radio_bus traffic traffic.airfield traffic.classes "
          "traffic.ground traffic.motion traffic.tower traffic.mover traffic.phraseology").split():
    sys.modules[n] = M()
sys.modules["config"].BASE_DIR = ROOT
sys.modules["config"].cfg.flightgear.freq_tolerance = 0.01
sys.modules["atc_engine.runway"].reciprocal = lambda r: f"{(int(r[:2]) + 17) % 36 + 1:02d}"
sys.modules["atc_engine.prompts"]._spoken_runway = str

def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec); sys.modules[name] = mod; spec.loader.exec_module(mod)
    return mod
brain = load("atc_engine.brain", "atc_engine/brain.py")
m = load("manager_under_test", "traffic/manager.py")

# readbacks and chat filter
ctx = M(); ctx.runways = [{"id": "17"}, {"id": "35"}]
brain.state.assigned = {"runway": "17", "altitude": 3000}
assert brain._check_readback("maintain three thousand feet", ctx) == ""
assert brain._check_readback("maintain two thousand feet", ctx) != ""
for text in ("you are clear to land", "go around", "descend now", "turn left", "lineup and wait", "hold position"):
    assert brain._CONTROL.search(text), text

# a sequenced user still gets a landing clearance
tm = m.TrafficManager(M()); tm._get_freq = lambda *a: 118.0; said = []
tm._tell_user = lambda c, t: said.append(t); tm._sequence, tm._eta = "done", 30.0
tm.tower.arrivals = []; tm.tower.landing_hold = lambda k: ""
c = M(); c.sim.on_ground = False; c.sim.com1 = 118.0
m.atc_state.landing_cleared = False; m.atc_state.identified = True; m.atc_state.assigned = {}
m.runway_state.user_wants_landing = True; m.CLEAR_TO_LAND_AT = 60; m.wind_phrase = lambda *a: "wind calm"
tm._call_user(c, {"id": "17"})
assert said and "cleared to land" in said[0]

# watchdog removes a stuck aircraft, and a crashed task removes its aircraft
async def scenario():
    tm = m.TrafficManager(M())
    tm.aircraft = {1: M(state="LINEUP", callsign="A"), 2: M(state="PARKED", callsign="B")}
    tm._remove_stuck()
    await asyncio.sleep(901); tm._remove_stuck()
    assert list(tm.aircraft) == [2]
    async def boom(): raise ValueError("expected by this test")
    tm._start(boom(), 2); await asyncio.sleep(1)
    assert not tm.aircraft
    tm._purged_session = True; tm._reserved = {3: "A1"}; tm.reset()
    assert not tm._reserved and not tm._purged_session

started = time.perf_counter()
virtual_clock.run(scenario())
print(f"all checks passed ({time.perf_counter() - started:.2f} s real for 15 simulated minutes)")
