"""Speech and the radio receiver.

Clips are synthesized before they go on air, and one audio stream stays open. Tuning in only
moves the playback position, so it is immediate and lands where the transmission really is.
"""
import asyncio
import os
import threading
import time
from collections import OrderedDict

import edge_tts
import numpy as np
import sounddevice as sd

from config import cfg
from flightgear.client import send_fg_atc_text

RATE = 24000
CACHE_SIZE = 64


class _Receiver:
    def __init__(self):
        self._lock = threading.Lock()
        self._source = None          # [owner, samples, position, loop length or None]
        self._stream = None
        self.muted = False           # half duplex: nothing is heard while the pilot transmits

    def _fill(self, out, frames, time_info, status):
        out.fill(0)
        with self._lock:
            if self._source is None:
                return
            _, data, pos, loop = self._source
            self._source[2] = pos + frames            # time passes even when muted
        if self.muted:
            return
        index = pos + np.arange(frames)
        if loop:
            index = np.where(index >= 0, index % loop, index)
        valid = (index >= 0) & (index < len(data))
        out[valid, 0] = data[index[valid]]

    def play(self, owner: str, data: np.ndarray, offset_sec: float = 0.0, loop_sec: float | None = None):
        if self._stream is None:
            self._stream = sd.OutputStream(samplerate=RATE, channels=1, dtype="int16",
                                           latency="low", callback=self._fill)
            self._stream.start()
        loop = int(loop_sec * RATE) if loop_sec else None
        source = [owner, data, int(offset_sec * RATE), loop]
        with self._lock:
            self._source = source
        return source

    def stop(self, owner: str, source=None):
        """Silence `owner`; with `source`, only if that exact playback is still on."""
        with self._lock:
            if self._source and self._source[0] == owner and (source is None or self._source is source):
                self._source = None


receiver = _Receiver()
_clips: OrderedDict = OrderedDict()      # (text, voice) -> task giving samples


async def _decode(args: list[str], data: bytes | None = None) -> np.ndarray:
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-v", "error", *args, "-f", "s16le", "-ac", "1", "-ar", str(RATE), "pipe:1",
        stdin=asyncio.subprocess.PIPE if data else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE)
    out, _ = await proc.communicate(data)
    if proc.returncode:
        raise RuntimeError("ffmpeg could not decode the audio")
    return np.frombuffer(out, dtype=np.int16)


async def _render(text: str, voice: str) -> np.ndarray | None:
    for attempt in range(3):              # the voice service drops connections now and then
        try:
            mp3 = bytearray()
            async for part in edge_tts.Communicate(text, voice, rate=cfg.audio.rate).stream():
                if part["type"] == "audio":
                    mp3.extend(part["data"])
            return await _decode(["-i", "pipe:0"], bytes(mp3))
        except Exception:
            if attempt == 2:
                raise
            await asyncio.sleep(1.0 + attempt)


async def synthesize(text: str, voice: str | None = None) -> np.ndarray:
    """Samples for this line. Cached, so a second request (tuning in) costs nothing."""
    key = (text, voice or cfg.audio.voice)
    task = _clips.get(key)
    if task is None:
        task = _clips[key] = asyncio.create_task(_render(*key))
        while len(_clips) > CACHE_SIZE:
            _clips.popitem(last=False)
    try:
        return await asyncio.shield(task)      # one caller giving up must not cancel the others
    except Exception:
        _clips.pop(key, None)
        raise


async def stop_atc_audio():
    """Stops radio transmissions (ATIS stops through its own task)."""
    receiver.stop("radio")


async def play_radio_clip(text: str, voice: str | None = None, start_sec: float = 0.0,
                          show_subtitle: bool = True):
    """Plays a transmission, joining it start_sec after it began."""
    asked = time.monotonic()
    data = await synthesize(text, voice)
    if start_sec > 0:
        start_sec += time.monotonic() - asked      # the transmission carried on meanwhile
    remaining = len(data) / RATE - start_sec
    if remaining <= 0:
        return
    if show_subtitle:
        send_fg_atc_text(text)
    source = receiver.play("radio", data, start_sec)
    try:
        await asyncio.sleep(remaining)
    finally:
        receiver.stop("radio", source)


async def speak_atc(text: str, show_subtitle: bool = True, voice: str | None = None):
    print(f"[ATC]: {text}")
    await play_radio_clip(text, voice=voice, show_subtitle=show_subtitle)


_atis: tuple | None = None      # ((path, mtime), samples)


async def play_atis_stream(mp3_path: str, start_sec: float, silence_wait: float = 0.0):
    """Plays the cached ATIS from where the broadcast is now, pausing between repeats."""
    global _atis
    asked = time.monotonic()
    key = (mp3_path, os.path.getmtime(mp3_path))
    if _atis is None or _atis[0] != key:
        _atis = (key, await _decode(["-i", mp3_path]))
    data = _atis[1]
    offset = start_sec - silence_wait + (time.monotonic() - asked)
    source = receiver.play("atis", data, offset)
    try:
        await asyncio.sleep(max(0.0, len(data) / RATE - offset))
    finally:
        receiver.stop("atis", source)
