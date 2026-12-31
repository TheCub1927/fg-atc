import math
from dataclasses import dataclass
from traffic.classes import CLASSES, Perf
from traffic.motion import KT, add, unit, Path

FT = 3.28084
GLIDE = math.tan(math.radians(3.0))


def approach(value, target, step):
    return min(target, value + step) if value < target else max(target, value - step)

@dataclass
class AIAircraft:
    slot_id: int
    callsign: str
    aircraft_type: str
    model_path: str
    voice_id: str
    frame: object
    field_ft: float
    perf: Perf = CLASSES["medium"]
    backtrack: bool = False
    queued_at: float = 0.0
    x: float = 0.0
    y: float = 0.0
    heading: float = 0.0
    state: str = "PARKED"
    spot_name: str | None = None
    assigned_runway: str = ""

    agl_ft: float = 0.0
    v: float = 0.0             # m/s, always positive
    pitch: float = 0.0
    roll: float = 0.0
    reverse: bool = False
    mode: str = "IDLE"         # IDLE, TAXI, TAKEOFF, APPROACH, ROLLOUT
    path: Path | None = None
    s: float = 0.0
    hold_s: float | None = None
    block_s: float | None = None
    granted: float = 0.0       # how far along the path Ground has cleared us
    held_since: float | None = None
    held_told: bool = False
    blocker: int | None = None
    squeeze: bool = False      # creeping out of a deadlock with no safety margin
    vmax: float = 15 * KT
    vs: float = 0.0            # ft/s
    travelled: float = 0.0
    aim_dist: float = 0.0      # metres still to run to the aiming point
    exit_xy: tuple | None = None   # where this arrival leaves the runway
    turnoff: float = 0.0           # the same, as metres along the runway

    lat = property(lambda self: self.frame.ll(self.x, self.y)[0])
    lon = property(lambda self: self.frame.ll(self.x, self.y)[1])
    alt_ft = property(lambda self: self.field_ft + self.agl_ft)
    on_ground = property(lambda self: self.agl_ft <= 0.0)
    speed_kts = property(lambda self: (-self.v if self.reverse else self.v) / KT)  # negative = pushback

    def follow(self, path: Path, speed_kts: float, reverse: bool = False, hold_s: float | None = None):
        self.path, self.s, self.vmax = path, 0.0, speed_kts * KT
        self.granted, self.block_s = 0.0, None
        self.reverse, self.hold_s, self.mode = reverse, hold_s, "TAXI"

    @property
    def arrived(self):
        if self.mode != "TAXI":
            return True
        assert self.path is not None
        stop = self.path.length if self.hold_s is None else self.hold_s
        return self.s >= stop - 1.5

    def start_takeoff(self):
        self.mode, self.reverse, self.travelled, self.vs = "TAKEOFF", False, 0.0, 0.0

    def start_approach(self, aim_xy, hdg, dist_m):
        self.heading, self.aim_dist, self.mode = hdg, dist_m, "APPROACH"
        self.x, self.y = add(aim_xy, unit(hdg), -dist_m)
        self.v = self.perf.v_app * KT
        self.agl_ft, self.pitch = dist_m * GLIDE * FT, self.perf.app_pitch
        self.vs = -self.v * GLIDE * FT

    def go_around(self):
        self.mode, self.travelled = "TAKEOFF", 0.0

    def tick(self, dt: float):
        if self.mode == "TAXI":
            self._taxi(dt)
        elif self.mode in ("TAKEOFF", "APPROACH", "ROLLOUT"):
            {"TAKEOFF": self._takeoff, "APPROACH": self._approach, "ROLLOUT": self._rollout}[self.mode](dt)
        else:
            self.v = 0.0

    def _move(self, dt):
        self.x, self.y = add((self.x, self.y), unit(self.heading), self.v * dt)
        self.travelled += self.v * dt

    def _taxi(self, dt):
        assert self.path is not None
        stop = self.path.length
        for limit in (self.hold_s, self.block_s):
            if limit is not None:
                stop = min(stop, limit)
        vmax = 4 * KT if self.reverse else self.vmax
        target = self.path.speed_limit(self.s, vmax, 0.7, stop)
        if stop - self.s > 1.0:
            target = max(target, 0.8)          # creep the last metre
        self.v = approach(self.v, target, (0.7 if target > self.v else 1.5) * dt)
        self.s = min(self.s + self.v * dt, max(self.s, stop))
        if stop - self.s < 0.5:
            self.v = 0.0
        self.x, self.y = self.path.point(self.s)
        hdg = self.path.heading(self.s)
        self.heading = (hdg + 180.0) % 360.0 if self.reverse else hdg
        self.pitch = self.roll = self.agl_ft = 0.0

    def _takeoff(self, dt):
        p = self.perf
        airborne = self.agl_ft > 0.0
        if not airborne:
            self.v = min(p.v_initial * KT, self.v + p.accel * dt)
            if self.v >= p.vr * KT:
                self.pitch = approach(self.pitch, p.pitch_up, p.rot_rate * dt)
            if self.pitch >= p.pitch_up * 0.5:
                self.agl_ft, self.vs = 0.1, 0.0
        else:
            low = self.agl_ft < 1500.0
            target = (p.v_initial if low else p.v_climb) * KT
            self.v = approach(self.v, target, (1.2 if self.v < p.v_initial * KT else 0.6) * dt)
            self.vs = approach(self.vs, p.climb_fpm * (1.0 if low else 0.8) / 60.0, p.climb_fpm / 300.0 * dt)
            self.agl_ft += self.vs * dt
            fpa = math.degrees(math.atan2(self.vs / FT, self.v))
            self.pitch = approach(self.pitch, min(15.0, fpa + p.pitch_up * 0.5), p.rot_rate * dt)
        self._move(dt)

    def _approach(self, dt):
        p = self.perf
        if self.agl_ft > p.flare_ft:
            self.vs = -self.v * GLIDE * FT
            self.pitch = p.app_pitch
        else:           # flare: sink rate eases smoothly from the glide path down to 2 ft/s
            glide = self.v * GLIDE * FT
            self.vs = -(2.0 + max(0.0, glide - 2.0) * self.agl_ft / p.flare_ft)
            self.pitch = approach(self.pitch, p.app_pitch + 3.5, 1.5 * dt)
        self.agl_ft += self.vs * dt
        self.aim_dist -= self.v * dt
        self._move(dt)
        if self.agl_ft <= 0.0:
            self.agl_ft, self.vs, self.mode = 0.0, 0.0, "ROLLOUT"

    def _rollout(self, dt):
        self.pitch = approach(self.pitch, 0.0, 1.5 * dt)     # nose comes down gently
        slow = min(30.0, self.perf.v_app * 0.3) * KT
        if self.exit_xy:        # don't crawl down a long runway: stay quick until the exit is near
            left = math.dist((self.x, self.y), self.exit_xy)
            slow = max(slow, min(70.0 * KT, math.sqrt(slow * slow + 2 * 1.0 * left)))
        self.v = max(slow, self.v - 1.8 * dt)
        self._move(dt)
