"""Flat-earth helpers and a 'rail' path: aircraft move by distance along a line, so they cannot leave it."""
import bisect
import itertools
import math

KT = 0.514444          # m/s per knot
M_PER_DEG = 111320.0


class Frame:
    """Local metres east/north around an airport."""

    def __init__(self, lat0: float, lon0: float):
        self.lat0, self.lon0 = lat0, lon0
        self.k = math.cos(math.radians(lat0))

    def xy(self, lat, lon):
        return ((lon - self.lon0) * M_PER_DEG * self.k, (lat - self.lat0) * M_PER_DEG)

    def ll(self, x, y):
        return (self.lat0 + y / M_PER_DEG, self.lon0 + x / (M_PER_DEG * self.k))


def unit(hdg_deg):
    r = math.radians(hdg_deg)
    return (math.sin(r), math.cos(r))


def bearing(a, b):
    return math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) % 360.0


def turn_angle(h1, h2):
    return (h2 - h1 + 540.0) % 360.0 - 180.0


def add(p, u, d):
    return (p[0] + u[0] * d, p[1] + u[1] * d)


class Path:
    def __init__(self, points, radius=30.0, lat_accel=0.8):
        pts = [points[0]]
        for p in points[1:]:
            if math.dist(p, pts[-1]) > 0.5:
                pts.append(p)
        if len(pts) < 2:
            pts.append(add(pts[0], (0, 1), 0.6))

        out, slow = [pts[0]], []   # slow: (first index, last index, max m/s)
        for a, v, b in zip(pts, pts[1:], pts[2:]):
            la, lb = math.dist(a, v), math.dist(v, b)
            theta = math.radians(abs(turn_angle(bearing(a, v), bearing(v, b))))
            if theta < math.radians(3):
                out.append(v)
                continue
            t = math.tan(min(theta, math.radians(150)) / 2)
            d = min(radius * t, 0.45 * la, 0.45 * lb)
            p0 = add(v, ((a[0] - v[0]) / la, (a[1] - v[1]) / la), d)
            p2 = add(v, ((b[0] - v[0]) / lb, (b[1] - v[1]) / lb), d)
            first = len(out)
            for i in range(11):
                u = i / 10
                out.append(tuple((1 - u) ** 2 * p0[j] + 2 * u * (1 - u) * v[j] + u * u * p2[j] for j in (0, 1)))
            slow.append((first, len(out) - 1, max(2.5, math.sqrt(lat_accel * d / t))))
        out.append(pts[-1])

        self.pts, self.s = out, [0.0]
        for a, b in itertools.pairwise(out):
            self.s.append(self.s[-1] + math.dist(a, b))
        self.length = self.s[-1]
        self.slow = [(self.s[i], self.s[j], v) for i, j, v in slow]

    def point(self, s):
        s = max(0.0, min(self.length, s))
        i = max(1, min(len(self.s) - 1, bisect.bisect_left(self.s, s)))
        seg = self.s[i] - self.s[i - 1]
        f = (s - self.s[i - 1]) / seg if seg > 1e-9 else 0.0
        a, b = self.pts[i - 1], self.pts[i]
        return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)

    def heading(self, s):
        s = max(2.0, min(self.length - 2.0, s))
        return bearing(self.point(s - 2.0), self.point(s + 2.0))

    def nearest_s(self, p):
        best = (math.inf, 0.0)
        for i, (a, b) in enumerate(zip(self.pts, self.pts[1:])):
            dx, dy = b[0] - a[0], b[1] - a[1]
            f = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy or 1.0)))
            d = math.dist(p, (a[0] + f * dx, a[1] + f * dy))
            if d < best[0]:
                best = (d, self.s[i] + f * (self.s[i + 1] - self.s[i]))
        return best[1]

    def speed_limit(self, s, vmax, decel, stop_s):
        v = min(vmax, math.sqrt(2 * decel * max(0.0, stop_s - s)))
        for s0, s1, vc in self.slow:
            if s1 >= s:
                v = min(v, math.sqrt(vc * vc + 2 * decel * max(0.0, s0 - s)))
        return v
