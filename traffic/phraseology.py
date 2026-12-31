import random
import re

from atc_engine.prompts import _spoken_runway, _spoken_taxiway
from flightgear.client import callsign_to_phonetic as spoken


def wind_phrase(wind_dir: int, wind_kts: int) -> str:
    return "wind calm" if wind_kts < 3 else f"wind {wind_dir:03d} degrees at {wind_kts} knots"


def _ctaf(field: str, cs: str, msg: str) -> list[tuple[bool, str]]:
    # "Kajjansi Airfield" is said "Kajjansi"
    name = " ".join(re.sub(r"\b(international|intl|airport|airfield|aerodrome|airstrip|regional|municipal)\b",
                           "", field, flags=re.I).split())
    if not name:
        return [(False, f"Traffic, {cs}, {msg}.")]
    return [(False, f"{name} traffic, {cs}, {msg}, {name}.")]


class AIPhraseology:
    """Each method returns the lines of an exchange as (is_atc, text)."""

    @staticmethod
    def request_push(callsign, spot, atis, towered=True, field=""):
        cs = spoken(callsign)
        if not towered:
            return []  # No pushback clearance calls on CTAF
        return [(False, f"Ground, {cs}, at {spot} with information {atis}, request push and start.")]

    @staticmethod
    def push_approved(callsign, towered=True, field=""):
        cs = spoken(callsign)
        if not towered:
            return []
        return [(True, f"{cs}, Ground, push and start approved."),
                (False, f"Push and start approved, {cs}.")]

    @staticmethod
    def request_taxi(callsign, spot, atis, towered=True, field=""):
        cs = spoken(callsign)
        if not towered:
            return []  # Handled in taxi_clearance self-announce
        return [(False, random.choice([
            f"Ground, {cs}, at {spot} with information {atis}, request taxi.",
            f"{cs}, {spot}, we have {atis}, ready for taxi.",
        ]))]

    @staticmethod
    def taxi_clearance(callsign, rwy, taxiways, towered=True, field=""):
        cs, r = spoken(callsign), _spoken_runway(rwy)
        if not towered:
            return _ctaf(field, cs, f"taxiing Runway {r}")
        via = f" via {', '.join(_spoken_taxiway(t) for t in taxiways)}" if taxiways else ""
        return [(True, f"{cs}, Ground, taxi to holding point Runway {r}{via}."),
                (False, f"Holding point Runway {r}{via}, {cs}.")]

    @staticmethod
    def ready_for_departure(callsign, rwy, towered=True, field=""):
        cs, r = spoken(callsign), _spoken_runway(rwy)
        if not towered:
            return []  # Pilot waits visually at hold-short until runway is clear
        return [(False, f"Tower, {cs}, holding short Runway {r}, ready for departure.")]

    @staticmethod
    def hold_short(callsign, rwy, reason, towered=True, field=""):
        cs, r = spoken(callsign), _spoken_runway(rwy)
        if not towered:
            return []  # Self-regulated hold; no ATC to tell them to hold short
        return [(True, f"{cs}, hold short of Runway {r}, {reason}."),
                (False, f"Holding short Runway {r}, {cs}.")]

    @staticmethod
    def line_up(callsign, rwy, backtrack, towered=True, field=""):
        cs, r = spoken(callsign), _spoken_runway(rwy)
        if not towered:
            action = "backtracking Runway" if backtrack else "lining up Runway"
            return _ctaf(field, cs, f"{action} {r}")
        action = "backtrack and line up" if backtrack else "line up and wait"
        return [(True, f"{cs}, {action} Runway {r}."),
                (False, f"{action.capitalize()} Runway {r}, {cs}.")]

    @staticmethod
    def takeoff(callsign, rwy, wind, towered=True, field=""):
        cs, r = spoken(callsign), _spoken_runway(rwy)
        if not towered:
            return _ctaf(field, cs, f"taking off Runway {r}")
        return [(True, f"{cs}, {wind}, Runway {r}, cleared for takeoff."),
                (False, f"Cleared for takeoff Runway {r}, {cs}.")]

    @staticmethod
    def report_final(callsign, rwy, dist_nm, towered=True, field=""):
        cs, r = spoken(callsign), _spoken_runway(rwy)
        if not towered:
            return _ctaf(field, cs, f"{dist_nm:.0f} mile final Runway {r}")
        return [(False, f"Tower, {cs}, {dist_nm:.0f} mile final Runway {r}."),
                (True, f"{cs}, Tower, continue approach Runway {r}.")]

    @staticmethod
    def landing(callsign, rwy, wind, towered=True, field=""):
        cs, r = spoken(callsign), _spoken_runway(rwy)
        if not towered:
            return _ctaf(field, cs, f"short final, landing Runway {r}")
        return [(True, f"{cs}, {wind}, Runway {r}, cleared to land."),
                (False, f"Cleared to land Runway {r}, {cs}.")]

    @staticmethod
    def go_around(callsign, reason, rwy="", towered=True, field=""):
        cs = spoken(callsign)
        if not towered:
            r = f" Runway {_spoken_runway(rwy)}" if rwy else ""
            return _ctaf(field, cs, f"going around{r}, {reason}")
        return [(True, f"{cs}, go around, {reason}."), (False, f"Going around, {cs}.")]

    @staticmethod
    def runway_vacated(callsign, rwy, stand, taxiways=(), towered=True, field=""):
        cs, r = spoken(callsign), _spoken_runway(rwy)
        if not towered:
            return _ctaf(field, cs, f"clear of Runway {r}")
        via = f" via {', '.join(_spoken_taxiway(t) for t in taxiways)}" if taxiways else ""
        return [(False, f"Ground, {cs}, vacated Runway {r}, request taxi to {stand}."),
                (True, f"{cs}, Ground, taxi to {stand}{via}."),
                (False, f"Taxi to {stand}{via}, {cs}.")]
