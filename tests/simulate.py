"""Headless traffic run: your real manager, tower, ground, mover and airfield on simulated time.

  python tests/simulate.py --groundnet HUEN.groundnet.xml --geojson HUEN.geojson --seeds 10 --hours 1
  python tests/simulate.py ... --seed 7 --verbose        # replay one seed with every radio call

FlightGear, audio and the LLM are never touched. A scripted pilot (pilot.py) flies circuits through
your real brain.py and rules.py, and the wind reverses halfway through each run.
"""
import argparse, asyncio, collections, contextlib, dataclasses, importlib, io, json, math, os, random, re, sys, time, types
import pathlib
import xml.etree.ElementTree as ET

if os.environ.get("PYTHONHASHSEED") != "0":        # set iteration order must not differ between replays
    sys.exit(__import__("subprocess").call([sys.executable, *sys.argv], env={**os.environ, "PYTHONHASHSEED": "0"}))

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import virtual_clock

FIELD_FT = 3782.0
UNTOWERED = False
STUBBED = []                                       # modules replaced because they could not be imported


def fake(name, **attrs):
    mod = types.ModuleType(name); mod.__dict__.update(attrs); sys.modules[name] = mod
    parent, _, child = name.rpartition(".")
    if parent:
        try:
            importlib.import_module(parent)
        except ImportError:
            fake(parent, __path__=[])
        setattr(sys.modules[parent], child, mod)
    return mod


def need(name, **attrs):
    """Use the project's module if it imports, otherwise a stand-in."""
    try:
        importlib.import_module(name)
    except ImportError:
        fake(name, **attrs); STUBBED.append(name)


def headwind_runway(runways, wind_dir, wind_kts):
    return max(runways, key=lambda r: math.cos(math.radians(r["heading"] - wind_dir)))


def parse_groundnet(path):
    """Stand-in for airports.groundnet_loader."""
    def deg(text):
        d, m = text[1:].split()
        return (-1 if text[0] in "SW" else 1) * (int(d) + float(m) / 60.0)
    root = ET.parse(path).getroot()
    nodes, parking, edges = {}, [], []
    for p in root.iter("Parking"):
        ll = [deg(p.get("lat")), deg(p.get("lon"))]
        nodes[p.get("index")] = ll
        parking.append({"name": p.get("name"), "lat": ll[0], "lon": ll[1], "node_id": p.get("index"),
                        "heading": float(p.get("heading")), "apron": ""})
    for n in root.iter("node"):
        nodes[n.get("index")] = [deg(n.get("lat")), deg(n.get("lon"))]
    for a in root.iter("arc"):                     # arcs are listed once per direction
        edges.append([a.get("begin"), a.get("end"), a.get("name") or "", False, True])
    return {"nodes": nodes, "edges": edges, "parking": parking, "aprons": [], "holding_points": []}


def load_runways(path):
    out = []
    for f in json.load(open(path, encoding="utf-8"))["features"]:
        props = f["properties"]
        if props.get("aeroway") != "runway":
            continue
        pts = [(lat, lon) for lon, lat in f["geometry"]["coordinates"]]
        for ident in props["ref"].split("/"):
            a, b = pts[0], pts[-1]
            east = (b[1] - a[1]) * 111320.0 * math.cos(math.radians(a[0]))
            north = (b[0] - a[0]) * 111320.0
            hdg = math.degrees(math.atan2(east, north)) % 360.0
            if abs((hdg - int(ident[:2]) * 10 + 180) % 360 - 180) > 90:
                a, hdg = b, (hdg + 180) % 360
            out.append({"id": ident, "lat": a[0], "lon": a[1], "heading": hdg,
                        "length_m": math.hypot(east, north), "displaced_threshold_m": 0.0})
    return out


INBOX = []                                         # unprompted calls to the scripted pilot
LOG = []                                           # (simulated seconds, text) for the current seed


def note(text):
    LOG.append((time.monotonic(), text))


class Bus:
    """One transmission at a time per frequency, taking about as long as speech does."""
    def __init__(self):
        self.locks = collections.defaultdict(asyncio.Lock)

    async def exchange(self, freq, lines, about=None):
        async with self.locks[freq]:
            for _, role, text, *_ in lines:
                note(text)
                if UNTOWERED and role == "ATC":
                    print("[ATC at untowered field] " + text)
                await asyncio.sleep(len(text.split()) / 2.6 + 1.0)

    async def broadcast(self, freq, name, role, text, voice, to_user=False, **kw):
        if to_user:
            INBOX.append(text)
        await self.exchange(freq, [(name, role, text, voice, 0.0)])


def setup():
    need("airports.groundnet_loader", find_fg_groundnet=lambda icao: None, load_groundnet_graph=parse_groundnet)
    need("airports.runway_picker", pick_active_runway=headwind_runway)
    need("atc_engine.discipline", clean_taxiway=lambda ref: "" if str(ref).upper().startswith("RWY") else str(ref).strip())
    need("atc_engine.prompts", _spoken_runway=str, _spoken_taxiway=str)
    need("atc_engine.pattern_tracker", detect_circuit_leg=lambda *a: None)
    # always faked: these talk to the outside world
    fake("atc_engine.atis", atis_broadcaster=types.SimpleNamespace(get_current_letter=lambda: "Alpha"))
    fake("groq", Groq=object)
    fake("audio.radio_bus", FrequencyBus=Bus)
    fake("flightgear.client", callsign_to_phonetic=str, send_fg_atc_text=lambda *a, **k: None)
    importlib.import_module("airports.database").get_airport_info = lambda icao: {"elevation_ft": FIELD_FT}


async def simulate(mgr_mod, graph, runways, seed, args):
    hours = args.hours
    from flightgear.models import AircraftContext, SimTelemetry
    rng = random.Random(seed)
    wind = int(rng.choice(runways)["heading"])     # seeds spread across every runway end
    sim = SimTelemetry(fg_connected=True, lat=runways[0]["lat"] + 0.08, lon=runways[0]["lon"] + 0.08,
                       ground_elev=FIELD_FT, alt_msl=FIELD_FT, wind_dir=wind, wind_kts=8, com1=999.0)
    ctx = AircraftContext(sim=sim, phonetic_callsign="Five X-ray Alpha Bravo Charlie", airport_icao="HUEN", airport_name="Entebbe",
                          is_towered=not UNTOWERED,
                          facilities={"CTAF": 122.8} if UNTOWERED else {"TWR": 118.1, "GND": 121.7}, runways=runways)
    mgr = mgr_mod.TrafficManager(Bus())
    mgr_mod.get_sim_graph = lambda icao: graph
    problems, seen, done = {}, {}, collections.Counter()

    def problem(kind, key, text):
        problems.setdefault((kind, key), f"t={time.monotonic():.0f}s {text}")

    def why_stuck(ac, pilot):
        """What an aircraft was waiting for when it was removed."""
        out = [f"{ac.callsign} #{ac.slot_id} {ac.state} mode={ac.mode} at ({ac.x:.0f},{ac.y:.0f}) v={ac.v:.1f}"]
        if ac.mode == "TAXI" and ac.path is not None:
            end = ac.path.length if ac.hold_s is None else ac.hold_s
            who = {None: "nobody", 0: "YOU (the pilot)"}.get(ac.blocker, f"#{ac.blocker}")
            out.append(f"path {ac.s:.0f}/{end:.0f} m, cleared to {ac.granted:.0f} m, Ground says blocked by {who}")
        if ac.state in ("HOLD_SHORT", "LINEUP"):
            out.append(f"Tower hold: {mgr.tower.departure_hold(ac.slot_id) or 'none'}")
        out.append("runway occupants: " + (", ".join(f"#{k} {n}" for k, (n, _) in mgr.tower.occupants.items()) or "none"))
        out.append("arrivals: " + (", ".join(f"#{a.key} in {a.eta:.0f}s" for a in mgr.tower.arrivals) or "none"))
        if pilot:
            q = ac.frame.xy(*pilot.frame.ll(*pilot.xy))
            out.append(f"you are {math.dist(q, (ac.x, ac.y)):.0f} m away, airborne={pilot.agl > 0}")
        return " | ".join(out)

    real_despawn = mgr.despawn
    def despawn(slot):
        ac = mgr.aircraft.get(slot)
        if ac:
            done["finished" if ac.state in ("DEPARTED", "PARKED") else "removed early"] += 1
            note(f"[despawn] {ac.callsign} in {ac.state}")
            if ac.state not in ("DEPARTED", "PARKED"):
                problem("why", slot, why_stuck(ac, pilot))
        real_despawn(slot)
    mgr.despawn = despawn

    holder, pilot = {"ctx": ctx}, None
    if not args.no_pilot:
        import pilot as pilot_mod
        brain = sys.modules["atc_engine.brain"]
        brain._ask_model = lambda transcript, c: ("CHAT", "")       # no language model

        def ctx_for(role):
            holder["ctx"].tuned_role = role
            return holder["ctx"]
        pilot = pilot_mod.Pilot(brain, graph, runways, rng, ctx_for, INBOX, note, problem, time.monotonic,
                                lambda: list(mgr.aircraft.values()), not UNTOWERED)
    shifted = args.no_wind_shift
    loop_task = asyncio.create_task(mgr.run_loop(holder))
    while time.monotonic() < hours * 3600:
        await asyncio.sleep(0.5)
        current = holder["ctx"]
        if not shifted and time.monotonic() > hours * 1800:
            shifted, wind = True, (wind + 180) % 360
            note(f"[wind] now from {wind}")
        changes = {"wind_dir": wind}
        if pilot:
            pilot.step()
            changes.update(pilot.telemetry())
        ctx = dataclasses.replace(current, sim=dataclasses.replace(current.sim, **changes))
        if pilot:
            ctx.tuned_role = "GND" if pilot.role == "GND" else "TWR"
        holder["ctx"] = ctx
        if loop_task.done():
            problem("crash", "loop", f"traffic loop stopped: {loop_task.exception()!r}")
            break
        acs = list(mgr.aircraft.values())
        for ac in acs:
            if seen.get(ac.slot_id) != ac.state:
                seen[ac.slot_id] = ac.state
                note(f"[state] {ac.callsign} #{ac.slot_id} -> {ac.state} at ({ac.x:.0f},{ac.y:.0f})")
        for i, a in enumerate(acs):                # hulls overlapping while one of them moves
            for b in acs[i + 1:]:
                gap = math.dist((a.x, a.y), (b.x, b.y))
                # as in ground.py, passing a parked aircraft may be closer than two taxiing ones
                taxiing = all(c.mode == "TAXI" and c.state != "PARKED" for c in (a, b))
                limit = (a.perf.size + b.perf.size) * (1.0 if taxiing else 0.6)
                if a.on_ground and b.on_ground and max(a.v, b.v) > 0.5 and gap < limit:
                    problem("collision", (a.slot_id, b.slot_id),
                            f"{a.callsign} ({a.state}) and {b.callsign} ({b.state}) {gap:.0f} m apart")
        hot = [a for a in acs if a.state in ("TAKEOFF", "LANDING_ROLL") and a.on_ground]
        for a in hot:                  # the strip it is really on, whatever is "active" now
            strips = [mgr_mod.Runway(a.frame, r) for r in runways]
            rwy = next((r for r in strips if r.contains((a.x, a.y), 40.0)
                        and abs((r.hdg - a.heading + 180) % 360 - 180) < 20), None)
            if rwy:
                for b in acs:
                    if b is not a and b.on_ground and rwy.contains((b.x, b.y), 40.0):
                        problem("runway", (a.slot_id, b.slot_id),
                            f"{a.callsign} in {a.state} while {b.callsign} ({b.state}) is on the runway")
    if pilot:
        done["pilot circuits"] += pilot.circuits
        done["pilot go-arounds"] += pilot.go_arounds
    loop_task.cancel()
    for task in list(mgr._tasks):
        task.cancel()
    return problems, done


def run_seed(args, graph, runways, seed):
    for name in [n for n in sys.modules if n in (
            "traffic.manager", "atc_engine.runway", "atc_engine.brain", "atc_engine.rules",
            "airports.taxi_router", "pilot")]:
        del sys.modules[name]                      # fresh module state for every seed
        parent, _, child = name.rpartition(".")
        if parent in sys.modules and hasattr(sys.modules[parent], child):
            delattr(sys.modules[parent], child)    # or "from package import x" returns the old one
    random.seed(seed); LOG.clear(); INBOX.clear(); setup()
    loader = sys.modules["airports.groundnet_loader"]
    loader.find_fg_groundnet = lambda icao: pathlib.Path(args.groundnet)
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        mgr_mod = importlib.import_module("traffic.manager")
        problems, done = virtual_clock.run(simulate(mgr_mod, graph, runways, seed, args))
    text = out.getvalue()
    for kind, pattern in (("stuck", r"\[Watchdog\].*"), ("deadlock", r".*deadlocked.*"),
                          ("atc call", r"\[ATC at untowered.*"), ("exception", r"^(?!Traceback)\w*(?:Error|Exception)\b.*|\[Traffic Error\].*")):
        for i, line in enumerate(re.findall(pattern, text, re.M)):
            problems[(kind, i)] = line
    if not done and not problems:
        problems[("idle", 0)] = "no aircraft finished: " + " | ".join(sorted(set(text.splitlines()))[:3])
    if args.verbose:
        print(text)
        print("\n".join(f"{t:8.1f}  {line}" for t, line in LOG))
    return problems, done


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--groundnet", required=True)
    ap.add_argument("--geojson", required=True)
    ap.add_argument("--seeds", type=int, default=10)
    ap.add_argument("--start", type=int, default=0, help="first seed, to split long runs")
    ap.add_argument("--seed", type=int, help="replay just this one")
    ap.add_argument("--hours", type=float, default=1.0)
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--untowered", action="store_true", help="self-announce only, no controller")
    ap.add_argument("--no-pilot", action="store_true", help="AI traffic only")
    ap.add_argument("--no-wind-shift", action="store_true")
    args = ap.parse_args()
    global UNTOWERED
    UNTOWERED = args.untowered
    setup()
    loader = sys.modules["airports.groundnet_loader"].load_groundnet_graph
    graph, runways = loader(args.groundnet), load_runways(args.geojson)
    kinds, totals, failing = collections.Counter(), collections.Counter(), []
    for seed in [args.seed] if args.seed is not None else range(args.start, args.start + args.seeds):
        problems, done = run_seed(args, graph, runways, seed)
        totals += done
        if problems:
            failing.append(seed)
            found = collections.Counter(k for k, _ in problems)
            kinds += found
            first = {k: v for (k, _), v in reversed(list(problems.items()))}
            print(f"seed {seed}: {dict(found)}", flush=True)
            for kind, text in first.items():
                print(f"    {kind}: {text if kind == 'why' else text[:200]}")
    if STUBBED:
        print("stand-ins used for:", ", ".join(sorted(set(STUBBED))))
    print(f"aircraft: {dict(totals)} | problems: {dict(kinds)} | failing seeds: {failing}")
    sys.exit(bool(failing))


if __name__ == "__main__":
    main()
