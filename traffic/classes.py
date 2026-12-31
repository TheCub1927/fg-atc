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
    ("light", (
        "c172", "c150", "c152", "c177", "c182", "c206", "c208", "caravan",
        "pa28", "pa-28", "pa34", "cessna", "piper", "dr400", "beech", "bonanza",
        "baron", "mooney", "cirrus", "cub", "j3", "da40", "da42", "katana",
        "dhc2", "dhc-2", "dhc6", "dhc-6", "twinotter", "an2", "an-2", "pc6", "pc-6",
    )),
    ("heavy", (
        "747", "767", "777", "787", "a300", "a310", "a330", "a340", "a350", "a380",
        "md11", "md-11", "dc10", "dc-10", "l1011", "il76", "il-76", "il86", "il96",
        "c17", "c-17", "c5", "c-5", "c130", "c-130", "an124", "an225", "b52", "kc135",
    )),
    ("regional", (
        "bae146", "rj70", "rj85", "rj100", "avro", "fokker", "f50", "f70", "f100",
        "embraer", "erj", "e170", "e175", "e190", "e195", "crj", "atr", "dash8",
        "dhc8", "q400", "saab", "sf34", "s2000", "b1900", "kingair", "be20", "be99",
        "citation", "learjet", "gulfstream", "falcon", "do328", "dornier", "let410", "l410",
    )),
)

def classify(model_path: str) -> str | None:
    p = model_path.lower()
    if "balloon" in p:
        return None                      # not something that taxis at an airport
    return next((name for name, keys in _KEYS if any(k in p for k in keys)), "medium")
