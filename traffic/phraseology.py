import random

from atc_engine.prompts import _spoken_runway, _spoken_taxiway
from flightgear.client import callsign_to_phonetic as spoken


def wind_phrase(wind_dir: int, wind_kts: int) -> str:
    return "wind calm" if wind_kts < 3 else f"wind {wind_dir:03d} degrees at {wind_kts} knots"


class AIPhraseology:
    """Each method returns the lines of an exchange as (is_atc, text)."""

    @staticmethod
    def request_push(callsign, spot, atis):
        return (False, f"Ground, {spoken(callsign)}, at {spot} with information {atis}, request push and start.")

    @staticmethod
    def push_approved(callsign):
        cs = spoken(callsign)
        return [(True, f"{cs}, Ground, push and start approved."),
                (False, f"Push and start approved, {cs}.")]

    @staticmethod
    def request_taxi(callsign, spot, atis):
        cs = spoken(callsign)
        return (False, random.choice([
            f"Ground, {cs}, at {spot} with information {atis}, request taxi.",
            f"{cs}, {spot}, we have {atis}, ready for taxi.",
        ]))

    @staticmethod
    def taxi_clearance(callsign, rwy, taxiways):
        cs, r = spoken(callsign), _spoken_runway(rwy)
        via = f" via {', '.join(_spoken_taxiway(t) for t in taxiways)}" if taxiways else ""
        return [(True, f"{cs}, Ground, taxi to holding point Runway {r}{via}."),
                (False, f"Holding point Runway {r}{via}, {cs}.")]

    @staticmethod
    def ready_for_departure(callsign, rwy):
        cs, r = spoken(callsign), _spoken_runway(rwy)
        return (False, f"Tower, {cs}, holding short Runway {r}, ready for departure.")

    @staticmethod
    def hold_short(callsign, rwy, reason):
        cs, r = spoken(callsign), _spoken_runway(rwy)
        return [(True, f"{cs}, hold short of Runway {r}, {reason}."),
                (False, f"Holding short Runway {r}, {cs}.")]

    @staticmethod
    def line_up(callsign, rwy, backtrack):
        cs, r = spoken(callsign), _spoken_runway(rwy)
        action = "backtrack and line up" if backtrack else "line up and wait"
        return [(True, f"{cs}, {action} Runway {r}."),
                (False, f"{action.capitalize()} Runway {r}, {cs}.")]

    @staticmethod
    def takeoff(callsign, rwy, wind):
        cs, r = spoken(callsign), _spoken_runway(rwy)
        return [(True, f"{cs}, {wind}, Runway {r}, cleared for takeoff."),
                (False, f"Cleared for takeoff Runway {r}, {cs}.")]

    @staticmethod
    def report_final(callsign, rwy, dist_nm):
        cs, r = spoken(callsign), _spoken_runway(rwy)
        return [(False, f"Tower, {cs}, {dist_nm:.0f} mile final Runway {r}."),
                (True, f"{cs}, Tower, continue approach Runway {r}.")]

    @staticmethod
    def landing(callsign, rwy, wind):
        cs, r = spoken(callsign), _spoken_runway(rwy)
        return [(True, f"{cs}, {wind}, Runway {r}, cleared to land."),
                (False, f"Cleared to land Runway {r}, {cs}.")]

    @staticmethod
    def go_around(callsign, reason):
        cs = spoken(callsign)
        return [(True, f"{cs}, go around, {reason}."), (False, f"Going around, {cs}.")]

    @staticmethod
    def runway_vacated(callsign, rwy, stand):
        cs, r = spoken(callsign), _spoken_runway(rwy)
        return [(False, f"Ground, {cs}, vacated Runway {r}, request taxi to {stand}."),
                (True, f"{cs}, Ground, taxi to {stand}."),
                (False, f"Taxi to {stand}, {cs}.")]
