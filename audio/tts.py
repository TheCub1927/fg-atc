import asyncio
import os
import re
import tempfile
import edge_tts
from config import cfg
from flightgear.client import send_fg_atc_text

_active_proc: asyncio.subprocess.Process | None = None

async def stop_atc_audio():
    """Immediately stops any currently playing TTS audio (e.g. when tuning off ATIS)."""
    global _active_proc
    if _active_proc and _active_proc.returncode is None:
        try:
            _active_proc.terminate()
            await _active_proc.wait()
        except ProcessLookupError:
            pass
    _active_proc = None

def _split_sentences(text: str) -> list[str]:
    """Splits text into short chunks on sentence boundaries for fast first-byte playback."""
    parts = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()]
    return parts if parts else [text.strip()]

async def _synthesize_chunk(chunk: str) -> str:
    communicate = edge_tts.Communicate(chunk, cfg.audio.voice, rate=cfg.audio.rate)
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
        tmp_path = tmp.name
    await communicate.save(tmp_path)
    return tmp_path

async def speak_atc(text: str, show_subtitle: bool = True):
    global _active_proc
    await stop_atc_audio()

    print(f"[ATC]: {text}")
    if show_subtitle:
        send_fg_atc_text(text)

    chunks = _split_sentences(text)
    if not chunks:
        return

    # Kick off synthesis of the first sentence immediately, and queue the rest in parallel
    synth_tasks = [asyncio.create_task(_synthesize_chunk(c)) for c in chunks]

    try:
        for task in synth_tasks:
            tmp_path = await task
            try:
                cmd = ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", tmp_path]
                _active_proc = await asyncio.create_subprocess_exec(*cmd)
                await _active_proc.wait()
            finally:
                _active_proc = None
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
    except asyncio.CancelledError:
        for t in synth_tasks:
            if not t.done():
                t.cancel()
            else:
                try:
                    path = t.result()
                    if os.path.exists(path):
                        os.remove(path)
                except Exception:
                    pass
        await stop_atc_audio()

async def play_atis_stream(mp3_path: str, start_sec: float, silence_wait: float = 0.0):
    """Plays cached ATIS MP3, respecting the silent buffer between repeats."""
    global _active_proc
    await stop_atc_audio()

    try:
        if silence_wait > 0:
            await asyncio.sleep(silence_wait)

        cmd = ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"]
        if start_sec > 0.05:
            cmd.extend(["-ss", f"{start_sec:.2f}"])
        cmd.append(mp3_path)

        _active_proc = await asyncio.create_subprocess_exec(*cmd)
        await _active_proc.wait()
    except asyncio.CancelledError:
        await stop_atc_audio()
    finally:
        _active_proc = None
