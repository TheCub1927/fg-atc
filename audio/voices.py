import random
from config import cfg

_ATC_ROLES = ("GND", "TWR", "DEP", "APP", "DEL", "ATIS")

_ATC_VOICES: dict[str, str] = {r: cfg.audio.voice for r in _ATC_ROLES}

_ALIASES = {
    "ground": "GND", "delivery": "DEL", "tower": "TWR",
    "departure": "DEP", "approach": "APP", "atis": "ATIS",
}

def pick_ai_voice(used: set[str] | None = None) -> str:
    used = used or set()
    atc = set(_ATC_VOICES.values())
    pool = list(cfg.voices.pool) or [cfg.audio.voice]

    # Prefer voices not used by ATC and not already assigned to a live aircraft.
    available = [v for v in pool if v not in atc and v not in used]
    if not available:
        # Exhausted: reuse non-ATC voices first.
        available = [v for v in pool if v not in atc]
    if not available:
        # All voices are ATC voices: fall back to full pool.
        available = pool

    return random.choice(available)

def load_voices():
    pool = list(cfg.voices.pool) or [cfg.audio.voice]
    random.shuffle(pool)
    for i, role in enumerate(_ATC_ROLES):
        _ATC_VOICES[role] = pool[i % len(pool)]   # cycle if pool < roles

def atc_voice(role: str | None) -> str:
    key = (role or "TWR").upper()
    key = _ALIASES.get(key.lower(), key)
    return _ATC_VOICES.get(key, cfg.audio.voice)

# Auto-populate at import so callers never see the placeholder.
load_voices()