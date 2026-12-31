import asyncio
import os
import signal
import time

from airports import taxi_router
from atc_engine.atis import atis_broadcaster
from atc_engine.brain import process_transmission
from atc_engine.context import build_aircraft_context
from audio.ptt_stt import record_and_transcribe
from audio.radio_bus import FrequencyBus
from audio.tts import play_atis_stream, play_radio_clip, stop_atc_audio
from config import cfg
from flightgear.client import get_receiver, get_sim_telemetry, send_fg_atc_text
from flightgear.models import AircraftContext
from flightgear.radio_state import resolve_tuned_station
from traffic.manager import TrafficManager
from audio.voices import atc_voice
from typing import cast


async def tuning_loop(radio_bus: FrequencyBus):
    """Follows the COM1 knob closely; building the full context is too slow for that."""
    while True:
        try:
            sim = get_sim_telemetry()
            radio_on = cfg.debug.bypass_radio or sim.radio_powered
            await radio_bus.on_frequency_changed(sim.com1 if sim.fg_connected else None, radio_on)
        except Exception as e:
            print(f"[Tuning Warning]: {e}")
        await asyncio.sleep(0.05)


async def telemetry_loop(state: dict[str, AircraftContext | None]):
    last_hb = 0.0
    while True:
        try:
            ctx = await asyncio.to_thread(build_aircraft_context)
            state["ctx"] = ctx

            # Ping FlightGear once per second so the GUI shows "CONNECTED"
            now = time.monotonic()
            if ctx.sim.fg_connected and (now - last_hb) >= 1.0:
                send_fg_atc_text("")
                last_hb = now
        except Exception as e:
            print(f"[Telemetry Warning]: {e}")
        await asyncio.sleep(0.25)


async def atis_monitor_loop(state: dict[str, AircraftContext | None]):
    atis_task: asyncio.Task | None = None
    precache_task: asyncio.Task | None = None

    while True:
        try:
            await asyncio.sleep(0.1)
            ctx = state["ctx"]
            if ctx is None:
                continue

            if ctx.sim.fg_connected and "ATIS" in ctx.facilities:
                if precache_task is None or precache_task.done():
                    precache_task = asyncio.create_task(atis_broadcaster.ensure_cached(ctx))

            connected, active_role, tuned_mhz = resolve_tuned_station(ctx, quiet=True)
            on_atis = connected and active_role == "ATIS" and (cfg.debug.bypass_radio or ctx.sim.radio_powered)

            if on_atis and (atis_task is None or atis_task.done()):
                mp3_path, start_sec, silence_wait, broadcast = await atis_broadcaster.get_live_stream(ctx)
                # Re-verify pilot didn't tune off ATIS while awaiting get_live_stream
                still_conn, still_role, _ = resolve_tuned_station(ctx, quiet=True)
                if not (still_conn and still_role == "ATIS"):
                    continue

                if silence_wait > 0:
                    print(f"\n[ATIS {tuned_mhz:.3f} MHz]: (carrier pause {silence_wait:.1f}s -> starting from 0.0s)")
                else:
                    print(f"\n[ATIS {tuned_mhz:.3f} MHz @ {start_sec:.1f}s]: {broadcast}")
                atis_task = asyncio.create_task(
                    play_atis_stream(mp3_path, start_sec, silence_wait, distance_nm=ctx.dist_to_airport_nm)
                )
            elif not on_atis and atis_task and not atis_task.done():
                atis_task.cancel()
                atis_task = None
        except asyncio.CancelledError:
            if atis_task and not atis_task.done():
                atis_task.cancel()
            break
        except Exception as e:
            print(f"[ATIS Monitor Warning]: {e}")
            await asyncio.sleep(1.0)


class LiveContext:
    """Always reads the newest context. Speech-to-text runs after PTT, which may be long after the call."""

    def __init__(self, state):
        self._state = state

    def __getattr__(self, name):
        return getattr(self._state["ctx"], name)


async def voice_loop(state: dict[str, AircraftContext | None], radio_bus: FrequencyBus,
                     traffic_manager: TrafficManager, shutdown_event: asyncio.Event):
    while not shutdown_event.is_set():
        if state["ctx"] is None:
            await asyncio.sleep(0.1)
            continue

        transcript = await asyncio.to_thread(record_and_transcribe, cast(AircraftContext, LiveContext(state)), radio_bus)
        if not transcript:
            continue

        ctx = state["ctx"]
        if ctx is None:
            continue

        connected, active_role, tuned_mhz = resolve_tuned_station(ctx)
        if not connected or active_role == "ATIS":
            continue
        ctx.tuned_role = active_role

        if not cfg.debug.bypass_radio and not ctx.sim.radio_powered:
            print("[RADIO OFF] Aircraft avionics/COM1 unpowered. Transmission ignored.")
            continue

        # Which taxiways are already occupied by ground traffic, so we don't clear the
        # pilot onto one (head-to-head / deadlock protection), and the heading the pilot
        # is facing so taxi-to-apron never sends them onto a taxiway behind them.
        occupied = ()
        ac_heading = getattr(ctx.sim, "heading", None)
        if traffic_manager is not None:
            graph = taxi_router.get_taxi_graph(ctx.airport_icao, ctx.sim.lat, ctx.sim.lon)
            positions = [
                (ac.lat, ac.lon)
                for ac in traffic_manager.aircraft.values()
                if ac.on_ground
                and ac.state in ("TAXI_OUT", "TAXI_IN", "HOLD_SHORT")
                and ac.path is not None
            ]
            if positions:
                occupied = taxi_router.occupied_taxiway_refs(graph, positions)

        reply = await asyncio.to_thread(
            process_transmission, transcript, ctx, occupied=occupied, ac_heading=ac_heading,
        )
        if reply:
            await radio_bus.broadcast(
                freq_mhz=tuned_mhz,
                callsign=active_role.title(),
                sender_type="ATC",
                text=reply,
                voice_id=atc_voice(active_role),
                to_user=True,
            )
        else:
            radio_bus.release(tuned_mhz)
            print("[ATC]: (Radio silence — readback correct)")


async def main():
    print("=== FlightGear AI ATC + Traffic Engine Ready ===")
    print("[INFO] Press Ctrl+C once for a graceful exit; press again to force quit.")
    state: dict[str, AircraftContext | None] = {"ctx": None}

    radio_bus = FrequencyBus(play_clip_fn=play_radio_clip, stop_clip_fn=stop_atc_audio)
    traffic_manager = TrafficManager(radio_bus=radio_bus)

    get_receiver()
    telemetry_task = asyncio.create_task(telemetry_loop(state))
    tuning_task = asyncio.create_task(tuning_loop(radio_bus))
    atis_task = asyncio.create_task(atis_monitor_loop(state))
    traffic_task = asyncio.create_task(traffic_manager.run_loop(state))

    shutdown_event = asyncio.Event()

    def request_shutdown():
        if shutdown_event.is_set():
            print("\n[SHUTDOWN] Forced exit.")
            for task in asyncio.all_tasks(asyncio.get_running_loop()):
                task.cancel()
            os._exit(1)
        print("\n[SHUTDOWN] Exiting gracefully... (Ctrl+C again to force)")
        shutdown_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, request_shutdown)

    voice_task = asyncio.create_task(voice_loop(state, radio_bus, traffic_manager, shutdown_event))

    def report_crash(task):
        if not task.cancelled() and task.exception():
            print(f"[FATAL] Voice loop stopped: {task.exception()!r}")
            shutdown_event.set()

    voice_task.add_done_callback(report_crash)

    try:
        await shutdown_event.wait()
    except asyncio.CancelledError:
        pass

    print("[SHUTDOWN] Stopping audio and background tasks...")
    await stop_atc_audio()

    for task in (telemetry_task, tuning_task, atis_task, traffic_task, voice_task):
        task.cancel()
    await asyncio.gather(telemetry_task, tuning_task, atis_task, traffic_task, voice_task,
                         return_exceptions=True)

    print("[SHUTDOWN] Goodbye.", flush=True)
    os._exit(0)       # the PTT wait runs in a thread that would otherwise keep the process alive


if __name__ == "__main__":
    asyncio.run(main())
