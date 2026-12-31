"""Runway geometry and runway-aware routing on the taxi graph."""
import heapq
import itertools
import math
import re
from typing import Any

from atc_engine.discipline import clean_taxiway
from traffic.motion import Path, add, bearing, turn_angle, unit

HOLD_DIST_M = 75.0      # holding point distance from runway centreline
MAX_TURN = 120.0        # anything sharper is a U-turn an airliner cannot make
RWY_TURN = 150.0        # leaving a runway: it is wide enough to swing round much further


class Runway:
    def __init__(self, frame, rwy: dict):
        self.hdg = float(rwy["heading"])
        self.start = frame.xy(rwy["lat"], rwy["lon"])     # PHYSICAL end, see database.py
        self.length = float(rwy.get("length_m") or 0.0) or 2500.0
        self.displaced = float(rwy.get("displaced_threshold_m") or 0.0)
        self.u = unit(self.hdg)

    def along_cross(self, p):
        dx, dy = p[0] - self.start[0], p[1] - self.start[1]
        return (dx * self.u[0] + dy * self.u[1], dx * self.u[1] - dy * self.u[0])

    def at(self, along, right=0.0):
        p = add(self.start, self.u, along)
        return add(p, (self.u[1], -self.u[0]), right)

    def contains(self, p, half_width=50.0):   # scenery nodes sit up to ~40 m off the navdata line
        a, c = self.along_cross(p)
        return -30.0 <= a <= self.length + 30.0 and abs(c) <= half_width


def _near_segment(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    f = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy or 1.0)))
    return math.dist(p, (a[0] + f * dx, a[1] + f * dy))


def turnaround(rwy, along, direction):
    """180-degree turn on the runway. direction +1 = currently rolling with rwy heading, -1 = against it."""
    return [rwy.at(along + direction * f, direction * r)
            for f, r in ((0, 0), (15, 16), (35, 20), (55, 0), (35, -6), (10, 0))]


class Airfield:
    def __init__(self, graph: dict, frame, runways: list[dict]):
        self.frame = frame
        self.nodes = {n: frame.xy(*ll) for n, ll in graph.get("nodes", {}).items()}
        self.runways = [Runway(frame, r) for r in runways if "lat" in r]
        self.adj: dict[Any, set[Any]] = {n: set() for n in self.nodes}
        self.named = [(self.nodes[e[0]], self.nodes[e[1]], clean_taxiway(e[2]))
                      for e in graph.get("edges", [])
                      if len(e) > 2 and e[0] in self.nodes and e[1] in self.nodes
                      and clean_taxiway(e[2])]
        for edge in graph.get("edges", []):
            u, v = edge[0], edge[1]
            if u in self.nodes and v in self.nodes and u != v:
                self.adj[u].add(v)
                if not (len(edge) > 4 and edge[4]):
                    self.adj[v].add(u)
        self.wide = {(a, b) for e in graph.get("edges", [])
                     if (len(e) > 3 and e[3]) or re.search(r"\d\d[LRC]?/\d\d", str(e[2] if len(e) > 2 else ""))
                     for a, b in ((e[0], e[1]), (e[1], e[0]))}
        self._stitch()
        self._ease_lead_ins({p.get("node_id") for p in graph.get("parking", [])})

    def _components(self):
        left, found = {n for n in self.nodes if self.adj[n]}, []
        while left:
            todo = [left.pop()]
            comp = set(todo)
            while todo:
                for m in self.adj[todo.pop()]:
                    if m not in comp:
                        comp.add(m)
                        todo.append(m)
            left -= comp
            found.append(comp)
        return sorted(found, key=len, reverse=True)

    def _stitch(self, max_gap=150.0):
        """Join orphaned gate clusters to the closest taxiway of the main network."""
        comps = self._components()
        if not comps:
            return
        main = set(comps[0])
        for k, island in enumerate(comps[1:]):
            best = None
            for a in main:
                for b in list(self.adj[a]):
                    pa, pb = self.nodes[a], self.nodes[b]
                    if b not in main:
                        continue
                    dx, dy = pb[0] - pa[0], pb[1] - pa[1]
                    for n in island:
                        p = self.nodes[n]
                        f = max(0.0, min(1.0, ((p[0] - pa[0]) * dx + (p[1] - pa[1]) * dy) / (dx * dx + dy * dy or 1.0)))
                        q = (pa[0] + f * dx, pa[1] + f * dy)
                        if best is None or math.dist(p, q) < best[0]:
                            best = (math.dist(p, q), n, a, b, q)
            if best and best[0] <= max_gap:
                _, n, a, b, q = best
                j = f"join{k}"                    # split the taxiway there and link the cluster
                self.nodes[j], self.adj[j] = q, {a, b, n}
                for m in (a, b, n):
                    self.adj[m].add(j)
                self.adj[a].discard(b)
                self.adj[b].discard(a)
                main |= island | {j}

    def _ease_lead_ins(self, stands):
        """Stand lead-ins that meet a taxiway in a sharp V get a curve joining further along,
        so aircraft can leave in either direction instead of being forced the long way."""
        lead = lambda a: a in stands or any(m in stands for m in self.adj[a])
        count = 0
        for n in list(self.nodes):
            for a in [a for a in self.adj[n] if lead(a)]:
                for b in [b for b in self.adj[n] if b != a and not lead(b)]:
                    pa, pn, pb = self.nodes[a], self.nodes[n], self.nodes[b]
                    length = math.dist(pn, pb)
                    if length < 1.0 or math.dist(pa, pn) < 1.0 or \
                            abs(turn_angle(bearing(pa, pn), bearing(pn, pb))) <= MAX_TURN:
                        continue
                    u = ((pb[0] - pn[0]) / length, (pb[1] - pn[1]) / length)
                    va = (pa[0] - pn[0], pa[1] - pn[1])
                    proj, perp = va[0] * u[0] + va[1] * u[1], abs(va[0] * u[1] - va[1] * u[0])
                    d = max(proj, 0.0) + max(perp * 0.6, 20.0)
                    if d < length - 2.0:
                        q = f"ease{count}"
                        count += 1
                        self.nodes[q], self.adj[q] = add(pn, u, d), {a, b, n}
                        self.adj[n].discard(b)
                        self.adj[b].discard(n)
                        for m in (a, b, n):
                            self.adj[m].add(q)
                    elif math.dist(pa, pb) < 300.0:
                        self.adj[a].add(b)
                        self.adj[b].add(a)

    def taxiway_names(self, path, end_s):
        """Names of the taxiways a route runs along (not the ones it only crosses)."""
        hits = []
        for s in range(0, int(min(path.length, end_s + 40.0)), 10):
            p, h = path.point(s), path.heading(s)
            hits.append(next((name for a, b, name in self.named
                              if _near_segment(p, a, b) < 8.0
                              and min(abs(turn_angle(h, bearing(a, b))), abs(turn_angle(h, bearing(b, a)))) < 25.0),
                             None))
        names = []
        for first, second in itertools.pairwise(hits):
            if first and first == second and (not names or names[-1] != first):
                names.append(first)
        return names

    def on_runway(self, node):
        return any(r.contains(self.nodes[node]) for r in self.runways)

    def nearest(self, p):
        linked = [n for n in self.nodes if self.adj[n]]
        return min(linked, key=lambda n: math.dist(p, self.nodes[n])) if linked else None

    def route(self, start, goal, avoid=()):
        """Dijkstra over (node, previous node) so turn angles can be checked."""
        queue, seen = [(0.0, start, "", [start])], set()
        while queue:
            cost, node, prev, path = heapq.heappop(queue)
            if node == goal:
                return path
            if (node, prev) in seen:
                continue
            seen.add((node, prev))
            for nxt in self.adj[node]:
                a, b = self.nodes[node], self.nodes[nxt]
                limit = RWY_TURN if (prev, node) in self.wide else MAX_TURN
                if prev and math.dist(a, b) > 1.0 and abs(turn_angle(
                        bearing(self.nodes[prev], a), bearing(a, b))) > limit:
                    continue
                along_rwy = self.on_runway(node) and self.on_runway(nxt)
                step = math.dist(a, b) * (20.0 if along_rwy else 1.0)
                if any(_near_segment(p, a, b) < 40.0 for p in avoid):
                    step *= 5.0                          # somebody is sitting there: go round
                heapq.heappush(queue, (cost + step, nxt, node, path + [nxt]))
        return None

    def plan_departures(self, stand: dict, rwy: Runway, perf, avoid=()):
        """All usable ways out, best first: (push Path or None, taxi Path, hold distance, backtrack).
        Backtracking is only offered when no entry leaves enough runway."""
        if avoid:                               # going round must never turn into a backtrack
            plans = self.plan_departures(stand, rwy, perf)
            detour = self._plan(stand, rwy, perf, avoid)
            return [p for p in detour if p[3] == (plans[0][3] if plans else False)] or plans
        return self._plan(stand, rwy, perf, ())

    def _plan(self, stand, rwy, perf, avoid):
        here = self.frame.xy(stand["lat"], stand["lon"])
        start = stand.get("node_id")
        if start not in self.nodes or not self.adj[start]:
            start = self.nearest(here)
        entries = [n for n in self.nodes
                   if rwy.contains(self.nodes[n]) and any(not rwy.contains(self.nodes[m]) for m in self.adj[n])]
        if start is None or not entries:
            return []
        entries.sort(key=lambda n: rwy.along_cross(self.nodes[n])[0])
        long_enough = [n for n in entries if rwy.length - rwy.along_cross(self.nodes[n])[0] >= perf.min_run]

        for backtrack, candidates in ((False, long_enough), (True, entries)):
            plans = []
            for entry in candidates:
                nodes = self.route(start, entry, avoid)
                if not nodes:
                    continue
                # cut the route where it first touches the runway
                first = next(i for i, n in enumerate(nodes) if rwy.contains(self.nodes[n]))
                pts = [self.nodes[n] for n in nodes[:first + 1]]
                along = rwy.along_cross(pts[-1])[0]
                pts[-1] = rwy.at(along)
                if len(pts) > 1 and math.dist(here, pts[0]) < 5.0:
                    pts = pts[1:]                        # the parking node IS the stand
                holding = self._holding_point(rwy, [here] + pts)
                if not backtrack and len(pts) > 1 and abs(turn_angle(bearing(pts[-2], pts[-1]), rwy.hdg)) > 135:
                    continue
                if backtrack:
                    turn_at = max(60.0, min(along - 80.0, 110.0))
                    pts += turnaround(rwy, turn_at, -1) + [rwy.at(turn_at + 45.0)]
                else:
                    pts += [rwy.at(along + 60.0), rwy.at(along + 110.0)]

                push = None
                if stand.get("heading") is not None and abs(turn_angle(
                        float(stand["heading"]), bearing(here, pts[0]))) > 100:
                    lead, out = bearing(here, pts[0]), bearing(pts[0], pts[1])
                    # tail goes opposite to the way we will taxi; if the taxiway runs straight
                    # on behind the stand, swing to one side so there is room to turn
                    tail_dir = lead + 90 if abs(turn_angle(lead, out)) < 45 else out + 180
                    tail = add(pts[0], unit(tail_dir), 35.0)
                    push = Path([here, pts[0], tail], radius=perf.turn_radius * 0.7)
                    taxi = Path([tail] + pts, radius=perf.turn_radius)
                else:
                    taxi = Path([here] + pts, radius=perf.turn_radius)
                plans.append((push, taxi, taxi.nearest_s(holding), backtrack))
                if backtrack:
                    break
            if plans:
                return sorted(plans, key=lambda p: p[1].length)
        return []


    @staticmethod
    def _holding_point(rwy, pts):
        """Point on the route HOLD_DIST_M from the centreline, just before the runway."""
        for a, b in zip(pts[::-1][1:], pts[::-1]):
            ca, cb = abs(rwy.along_cross(a)[1]), abs(rwy.along_cross(b)[1])
            if ca >= HOLD_DIST_M:
                f = (ca - HOLD_DIST_M) / max(1e-6, ca - cb)
                return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)
        return pts[0]

    def plan_arrivals(self, rwy: Runway, stand: dict, perf, avoid=()):
        """Ways off the runway to this stand, best first: (path, distance along runway to leave it).
        Exits ahead come before ones that need a turn-round."""
        goal = stand.get("node_id")
        here = self.frame.xy(stand["lat"], stand["lon"])
        if goal not in self.nodes or not self.adj[goal]:
            goal = self.nearest(here)
        earliest = rwy.displaced + perf.exit_min
        plans: list[tuple[bool, float, int, Path, float]] = []
        for node in list(self.nodes):
            if not (goal and rwy.contains(self.nodes[node])
                    and any(not rwy.contains(self.nodes[m]) for m in self.adj[node])):
                continue
            nodes = self.route(node, goal, avoid)
            if not nodes:
                continue
            along = rwy.along_cross(self.nodes[node])[0]
            ahead = along >= earliest
            turnoff = min(max(along - 60.0, earliest) if ahead else earliest, rwy.length - 120.0)
            lead = [rwy.at(turnoff)] if ahead else turnaround(rwy, turnoff, 1)
            path = Path(lead + [rwy.at(along)] + [self.nodes[n] for n in nodes[1:]] + [here],
                        radius=perf.turn_radius)
            plans.append((not ahead, path.length + (along if ahead else 2000.0), len(plans), path, turnoff))
        return [(p[3], p[4]) for p in sorted(plans, key=lambda p: p[:3])]
