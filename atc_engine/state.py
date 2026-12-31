import random
from collections import deque


def generate_squawk() -> str:
    while True:
        code = "".join(str(random.randint(0, 7)) for _ in range(4))
        if code not in ["7500", "7600", "7700", "1200", "7000", "0000"]:
            return code

class ATCState:
    def __init__(self):
        self.current_airport = None
        self.last_role: str | None = None
        self.identified = False
        self.atis_verified = False

        self.station_icao: str | None = None
        self.ifr_pending_readback = False
        self.squawk_assigned = False
        self.taxi_cleared = False
        self.takeoff_cleared = False
        self.landing_cleared = False
        self.taxi_in_cleared = False
        self.has_departed = False
        self.runway_entry = False
        self.expect_readback = ""
        self.route_steps: list[str] = []
        self.last_call = ""
        self.repeats = 0

        self.clearance_type: str | None = None  # "VFR_CIRCUITS", "VFR_DEPARTURE", or "IFR_CLEARANCE"
        self.assigned = {
            "squawk": None,
            "altitude": None,
            "destination": None,
            "runway": None,
            "runway_obj": None,
            "pattern_dir": "left",
        }
        self.radio_history = deque(maxlen=8)
        self.user_stand: tuple[float, float] | None = None
        self.taken_stands: list[tuple[float, float]] = []

    def switch_role(self, new_role: str | None):
        """Require fresh callsign check when tuning a new controller, while keeping clearances."""
        if new_role and new_role != self.last_role:
            if self.last_role is not None:
                self.identified = False
            self.last_role = new_role

    def reset_for_new_airport(self, icao: str):
        self.current_airport = icao
        self.last_role = None
        self.identified = False
        self.atis_verified = False
        self.taxi_cleared = False
        self.takeoff_cleared = False
        self.landing_cleared = False
        self.taxi_in_cleared = False
        self.route_steps, self.last_call, self.repeats = [], "", 0

    def log_exchange(self, pilot_text: str, atc_speech: str):
        self.radio_history.append({"role": "user", "content": pilot_text})
        self.radio_history.append({"role": "assistant", "content": atc_speech})
