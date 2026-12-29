"""Performance by aircraft class. The class is worked out from the model's path."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Perf:
    name: str
    size: float         # half-length in metres, for spacing on the ground
    vr: float           # knots
    v_initial: float
    v_climb: float
    v_app: float
    accel: float        # takeoff roll, m/s^2
    climb_fpm: float
    pitch_up: float     # rotation target, degrees
    rot_rate: float     # degrees per second
    app_pitch: float
    flare_ft: float
    aim_m: float        # glide path aiming point beyond the threshold
    final_nm: float     # 0 = use final_approach_nm from config
    taxi_kt: float
    turn_radius: float
    min_run: float      # metres of runway needed for takeoff
    exit_min: float     # earliest runway exit after the threshold
    gear_ft: float = 0.0  # raise if this class's wheels sink into the ground


CLASSES = {
    "light":    Perf("C172", 6, 55, 70, 90, 65, 1.6, 700, 9, 3.0, 1.0, 15, 180, 2.0, 12, 10, 600, 520),
    "regional": Perf("E145", 17, 125, 150, 200, 122, 1.9, 2300, 14, 2.8, 2.0, 25, 280, 0, 18, 22, 1600, 1500),
    "medium":   Perf("B738", 22, 145, 170, 220, 138, 1.9, 2500, 14, 2.5, 2.5, 30, 300, 0, 20, 30, 2000, 1800),
    "heavy":    Perf("B772", 34, 160, 180, 240, 148, 1.6, 2000, 12, 2.0, 3.0, 40, 320, 0, 16, 42, 2500, 2200),
}
_KEYS = (
    ("light", ("c172", "c150", "c152", "c182", "pa28", "cessna", "piper", "dr400")),
    ("heavy", ("747", "767", "777", "787", "a300", "a310", "a330", "a340", "a350", "a380", "md-11")),
    ("regional", ("bae146", "fokker", "embraer", "crj", "atr", "dash8", "q400")),
)


def classify(model_path: str) -> str | None:
    p = model_path.lower()
    if "balloon" in p:
        return None                      # not something that taxis at an airport
    return next((name for name, keys in _KEYS if any(k in p for k in keys)), "medium")
