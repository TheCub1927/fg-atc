"""Random traffic against the real Tower. Usage: python tests/fuzz_tower.py [seeds] [hours]"""
import pathlib, random, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from traffic.tower import Arrival, Departure, Tower, LANDING_TIME

def run(seed, hours):
    rng, tower = random.Random(seed), Tower()
    arrivals, departures, runway = {}, {}, {}      # key -> eta / (ready, run, heavy) / (free_at, heavy, departing)
    key, problems, served, longest = 0, [], 0, 0.0
    for t in range(int(hours * 3600)):
        for k, (free_at, heavy, departing) in list(runway.items()):
            if t >= free_at:
                del runway[k]
                if departing:
                    tower.departed(heavy)
        def update():
            tower.update(t, [Arrival(k, f"A{k}", e - t) for k, e in arrivals.items()],
                         [Departure(k, f"D{k}", r, run, heavy=h) for k, (r, run, h) in departures.items()],
                         {k: (str(k), f - t) for k, (f, _, _) in runway.items()})
        update()
        if rng.random() < 1 / 150:
            eta = rng.uniform(120, 300)
            if tower.room_for_arrival(eta):
                key += 1; arrivals[key] = t + eta; update()
        if rng.random() < 1 / 200 and len(departures) < 4:
            key += 1; departures[key] = (t, rng.uniform(90, 140), rng.random() < 0.15); update()
        for k in list(departures):
            if not tower.departure_hold(k):
                ready, length, heavy = departures.pop(k)
                longest = max(longest, t - ready)
                runway[k] = (t + length, heavy, True); served += 1; update()
        for k, eta in list(arrivals.items()):
            if t >= eta:
                del arrivals[k]
                if runway:
                    problems.append(f"t={t}: arrival {k} reached an occupied runway")
                else:
                    runway[k] = (t + LANDING_TIME, False, False); served += 1
                update()
        if len(runway) > 1:
            problems.append(f"t={t}: runway double-booked {list(runway)}")
        longest = max([longest] + [t - r for r, _, _ in departures.values()])
    return problems, served, longest

if __name__ == "__main__":
    seeds = int(sys.argv[1]) if len(sys.argv) > 1 else 50
    hours = float(sys.argv[2]) if len(sys.argv) > 2 else 4
    bad, total, worst = {}, 0, 0.0
    for seed in range(seeds):
        p, n, w = run(seed, hours)
        total += n; worst = max(worst, w)
        if p: bad[seed] = p
    print(f"{seeds} seeds x {hours} h: {total} movements, longest departure wait {worst:.0f} s, {len(bad)} failing seeds")
    for seed, p in list(bad.items())[:5]:
        print(" seed", seed, p[:3])
    sys.exit(bool(bad))
