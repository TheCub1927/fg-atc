import asyncio
import time
from atc_engine.atis import atis_broadcaster
from atc_engine.brain import process_transmission
from atc_engine.context import build_aircraft_context  # UPDATED IMPORT
from flightgear.client import get_receiver, send_fg_atc_text
from flightgear.models import AircraftContext
from audio.ptt_stt import record_and_transcribe
from audio.tts import speak_atc, play_atis_stream
from config import cfg
from flightgear.radio_state import resolve_tuned_station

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
            await asyncio.sleep(0.4)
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
                if silence_wait > 0:
                    print(f"\n[ATIS {tuned_mhz:.3f} MHz]: (carrier pause {silence_wait:.1f}s -> starting from 0.0s)")
                else:
                    print(f"\n[ATIS {tuned_mhz:.3f} MHz @ {start_sec:.1f}s]: {broadcast}")
                atis_task = asyncio.create_task(play_atis_stream(mp3_path, start_sec, silence_wait))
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

async def main():
    print("=== FlightGear AI ATC (Modular Engine) Ready ===")
    state: dict[str, AircraftContext | None] = {"ctx": None}
    
    get_receiver()  # Initialize the FlightGear UDP receiver
    asyncio.create_task(telemetry_loop(state))
    asyncio.create_task(atis_monitor_loop(state))

    while True:
        if state["ctx"] is None:
            await asyncio.sleep(0.1)
            continue

        transcript = await asyncio.to_thread(record_and_transcribe, state["ctx"])
        if not transcript:
            continue

        # Grab the latest live snapshot right when pilot finishes speaking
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

        reply = await asyncio.to_thread(process_transmission, transcript, ctx)
        if reply:
            await speak_atc(reply)
        else:
            print("[ATC]: (Radio silence — readback correct)")

if __name__ == "__main__":
    asyncio.run(main())
