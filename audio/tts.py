"""Speech and the radio receiver.

Clips are synthesized before they go on air, and one audio stream stays open. Tuning in only
moves the playback position, so it is immediate and lands where the transmission really is.
"""
import asyncio
import os
import re
import subprocess
import threading
import time
import math
from collections import OrderedDict

import edge_tts
import numpy as np
import sounddevice as sd  # type: ignore[import-untyped]

from audio import pace

if __name__ == "__main__":
    from types import SimpleNamespace
    cfg = SimpleNamespace(audio=SimpleNamespace(rate="+0%", voice="en-GB-RyanNeural"))  # type: ignore[assignment]
    def send_fg_atc_text(text: str) -> None:
        print(f"[FG SUBTITLE]: {text}")
else:
    from config import cfg  # type: ignore[assignment]
    from flightgear.client import send_fg_atc_text

RATE = 24000
CACHE_SIZE = 64

class _Receiver:
    def __init__(self):
        self._lock = threading.Lock()
        # owner -> [samples, position, loop length or None]. Multiple owners mix together
        # so ATIS can keep playing while a radio broadcast (or vice-versa) cuts in.
        self._sources: dict[str, list] = {}
        self._stream = None
        self.muted = False           # half duplex: nothing is heard while the pilot transmits

    def _fill(self, out, frames, time_info, status):
        out.fill(0)
        with self._lock:
            sources = list(self._sources.items())
        if not sources:
            return
        index_base = np.arange(frames)
        buf = np.zeros(frames, dtype=np.float32)
        finished = []
        for _owner, source in sources:
            data, pos, loop = source
            index = pos + index_base
            if loop:
                index = np.where(index >= 0, index % loop, index)
            valid = (index >= 0) & (index < len(data))
            if valid.any():
                buf[valid] += data[index[valid].astype(np.int64)].astype(np.float32)
            source[1] = pos + frames        # time passes even when muted
            if not loop and source[1] >= len(data):
                finished.append(_owner)
        with self._lock:
            for owner in finished:
                self._sources.pop(owner, None)
        if self.muted:
            return
        np.clip(buf, -32768, 32767, out=buf)
        out[:] = buf.reshape(-1, 1).astype(np.int16)

    def play(self, owner: str, data: np.ndarray, offset_sec: float = 0.0,
             loop_sec: float | None = None):
        if self._stream is None:
            self._stream = sd.OutputStream(samplerate=RATE, channels=1, dtype="int16",
                                           latency="high", callback=self._fill)   # fewer wake-ups
            self._stream.start()
        loop = int(loop_sec * RATE) if loop_sec else None
        source = [data, int(max(0.0, offset_sec) * RATE), loop]
        with self._lock:
            self._sources[owner] = source
        return source

    def stop(self, owner: str, source=None):
        """Silence `owner`; with `source`, only if that exact playback is still on."""
        with self._lock:
            cur = self._sources.get(owner)
            if cur is None:
                return
            if source is not None and cur is not source:
                return
            del self._sources[owner]        # the stream stays open: reopening it stalls


receiver = _Receiver()
_clips: OrderedDict = OrderedDict()      # (text, voice) -> task giving samples
_inflight: set[asyncio.Task] = set()      # tasks still running, evicted or not


def _retrieve(task: asyncio.Task) -> None:
    """Mark task exceptions as retrieved so evicted tasks don't log warnings."""
    _inflight.discard(task)
    if not task.cancelled():
        task.exception()

VHF_FILTER = (
    "highpass=f=450,"                                              # strip chest resonance
    "lowpass=f=2500,"                                               # strip studio air/clarity
    "equalizer=f=1300:t=q:w=1.5:g=6,"                               # nasal handheld/headset mic peak
    "acompressor=threshold=-22dB:ratio=8:attack=2:release=40,"      # squash vocal dynamics hard
    "asoftclip=type=tanh:param=2.5,"                                # subtle AM transmitter saturation
    "volume=1.3"
)

def _decode_sync(args: list[str], data: bytes | None = None, radio_fx: bool = True) -> np.ndarray:
    cmd = ["ffmpeg", "-v", "error", "-threads", "1", "-filter_threads", "1", *args]
    if radio_fx:
        cmd.extend(["-af", VHF_FILTER])
    cmd.extend(["-f", "s16le", "-ac", "1", "-ar", str(RATE), "pipe:1"])
    if os.name == "posix":
        cmd = ["nice", "-n", "10", *cmd]     # FlightGear gets the CPU first
    proc = subprocess.run(cmd, input=data, capture_output=True)
    if proc.returncode:
        raise RuntimeError("ffmpeg could not decode the audio")
    if not proc.stdout:
        raise RuntimeError("ffmpeg produced no audio")
    return np.frombuffer(proc.stdout, dtype=np.int16)


async def _decode(args: list[str], data: bytes | None = None, radio_fx: bool = True) -> np.ndarray:
    return await asyncio.to_thread(_decode_sync, args, data, radio_fx)

def _degrade_voice_signal(audio: np.ndarray, distance_nm: float, rng: np.random.Generator) -> np.ndarray:
    """Applies AM radio fading, squelch flutter, and slight frequency offset to the voice."""
    t = np.arange(len(audio), dtype=np.float32) / RATE
    degraded = audio.copy()

    # 1. Slight AM tuner frequency shift (15-35 Hz) for that hollow, metallic radio timbre
    shift_hz = rng.uniform(15.0, 35.0)
    degraded *= np.cos(2 * np.pi * shift_hz * t) * 0.25 + 0.85

    # 2. Voice fades in and out with the RF carrier (stronger effect at distance)
    fade_depth = min(0.65, 0.15 + (distance_nm * 0.012))
    p1, p2 = rng.uniform(0, 2 * np.pi, size=2)
    f1, f2 = rng.uniform(0.8, 2.2), rng.uniform(3.0, 6.0)
    voice_fade = (1.0 - fade_depth) + fade_depth * np.sin(2 * np.pi * f1 * t + p1) * np.cos(2 * np.pi * f2 * t + p2)
    degraded *= voice_fade

    # 3. Squelch dropouts / choppy breaks when signal is weak (> 15 NM)
    if distance_nm > 15.0:
        num_dropouts = rng.integers(1, max(2, int(distance_nm // 8)))
        for _ in range(num_dropouts):
            pos = int(rng.integers(0, max(1, len(degraded) - 2500)))
            drop_len = int(rng.integers(int(0.03 * RATE), int(0.11 * RATE)))  # 30ms - 110ms audio cut
            end = min(len(degraded), pos + drop_len)
            # Smooth tiny ramp so it doesn't click unnaturally
            env = np.ones(end - pos, dtype=np.float32)
            ramp = min(120, (end - pos) // 4)
            env[:ramp] = np.linspace(1.0, 0.05, ramp)
            env[ramp:-ramp] = 0.05
            env[-ramp:] = np.linspace(0.05, 1.0, ramp)
            degraded[pos:end] *= env

    # 4. Hard peak clipping on loud syllables (mic overload)
    clip_limit = 16000.0
    degraded = np.tanh(degraded / clip_limit) * clip_limit

    return degraded

def _generate_dynamic_static(length: int, base_level: float, distance_nm: float,
                             rng: np.random.Generator) -> np.ndarray:
    """Creates organic VHF static scaled by transmitter distance in nautical miles."""
    t = np.arange(length, dtype=np.float32) / RATE

    # Scale factor: 1.0x at 0 NM, ~2.5x at 25 NM, up to 5.5x at 60+ NM
    dist_factor = 1.0 + min(4.5, (max(0.0, distance_nm) / 18.0) ** 1.35)
    effective_level = base_level * dist_factor

    # 1. Warm colored noise
    raw = rng.normal(0.0, 1.0, size=length).astype(np.float32)
    kernel = np.array([0.25, 0.5, 0.25], dtype=np.float32)
    colored_noise = np.convolve(raw, kernel, mode="same")

    # 2. Slow RF fading (deeper fades when far away)
    fade_depth = min(0.55, 0.30 + (distance_nm * 0.005))
    p1, p2 = rng.uniform(0, 2 * np.pi, size=2)
    f1, f2 = rng.uniform(0.6, 1.8), rng.uniform(2.3, 4.5)
    fade = (1.0 - fade_depth) + fade_depth * np.sin(2 * np.pi * f1 * t + p1) * np.cos(2 * np.pi * f2 * t + p2)

    # 3. Rapid "picket-fencing" flutter
    flutter_freq = rng.uniform(8.0, 16.0)
    flutter = 0.85 + 0.15 * np.sin(2 * np.pi * flutter_freq * t + rng.uniform(0, 2 * np.pi))

    # 4. Random static crackles (more frequent at longer distances)
    crackles = np.zeros(length, dtype=np.float32)
    crackle_rate = int(2 + (distance_nm / 6.0))
    num_crackles = rng.integers(max(1, (length // RATE) * crackle_rate),
                                max(3, (length // RATE) * (crackle_rate + 3)))
    for _ in range(num_crackles):
        pos = int(rng.integers(0, max(1, length - 400)))
        burst_len = int(rng.integers(80, 350))
        end = min(length, pos + burst_len)
        env = np.hanning(end - pos).astype(np.float32)
        crackles[pos:end] += rng.normal(0.0, effective_level * rng.uniform(1.8, 3.2), size=end - pos) * env

    return (colored_noise * effective_level * fade * flutter) + crackles


def _apply_radio_framing(samples: np.ndarray, is_atis: bool = False,
                         distance_nm: float = 0.0) -> np.ndarray:
    """Wraps speech in distance-scaled VHF carrier noise and PTT squelch clicks."""
    rng = np.random.default_rng()
    audio = samples.astype(np.float32)

    # Slight voice signal drop-off at long range (down to 65% volume at 60+ NM)
    if distance_nm > 5.0:
        signal_gain = max(0.65, 1.0 - ((distance_nm - 5.0) * 0.006))
        audio *= signal_gain

    base_level = 160.0 if is_atis else 95.0
    if not is_atis:
        audio = _degrade_voice_signal(audio, distance_nm, rng)
    carrier_hiss = _generate_dynamic_static(len(audio), base_level, distance_nm, rng)
    audio = np.clip(audio + carrier_hiss, -32768, 32767)

    if is_atis:
        return audio.astype(np.int16)

    key_up_len = int(0.025 * RATE)
    tail_len = int(0.055 * RATE)
    key_up = rng.normal(0.0, 1800.0, size=key_up_len) * np.linspace(1.0, 0.1, key_up_len)
    squelch_tail = rng.normal(0.0, 2400.0, size=tail_len) * np.linspace(0.8, 0.0, tail_len)
    silence_pad = np.zeros(int(0.04 * RATE), dtype=np.float32)

    framed = np.concatenate([key_up, silence_pad, audio, squelch_tail])
    return np.clip(framed, -32768, 32767).astype(np.int16)

async def _render(text: str, voice: str, distance_nm: float = 0.0,
                  rate: str = "+0%") -> np.ndarray:
    for attempt in range(3):
        try:
            mp3 = bytearray()
            async for part in edge_tts.Communicate(text, voice, rate=rate).stream():
                if part["type"] == "audio":
                    data = part.get("data")
                    if data is not None:
                        mp3.extend(data)
            if not mp3:
                raise RuntimeError("edge-tts returned no audio")
            raw = await _decode(["-i", "pipe:0"], bytes(mp3), radio_fx=True)
            return await asyncio.to_thread(_apply_radio_framing, raw, False, distance_nm)
        except Exception:
            if attempt == 2:
                raise
            await asyncio.sleep(1.0 + attempt)
    raise RuntimeError("edge-tts failed to synthesize audio after 3 attempts")

async def synthesize(text: str, voice: str | None = None, distance_nm: float = 0.0) -> np.ndarray:
    """Samples for this line. Cached by (text, voice, 5-NM distance bucket)."""
    dist_bucket = round(max(0.0, distance_nm) / 5.0) * 5
    rate = getattr(cfg.audio, "slow_rate", "-10%") if text in pace.slow else cfg.audio.rate
    key = (text, voice or cfg.audio.voice, dist_bucket, rate)
    task = _clips.get(key)
    if task is None:
        task = _clips[key] = asyncio.create_task(_render(key[0], key[1], float(dist_bucket), rate))
        _inflight.add(task)
        task.add_done_callback(_retrieve)
        while len(_clips) > CACHE_SIZE:
            _clips.popitem(last=False)
    try:
        return await asyncio.shield(task)
    except Exception:
        _clips.pop(key, None)
        raise

async def stop_atc_audio():
    """Stops radio transmissions (ATIS stops through its own task)."""
    receiver.stop("radio")


async def play_radio_clip(text: str, voice: str | None = None, start_sec: float = 0.0,
                          show_subtitle: bool = True, distance_nm: float = 0.0):
    """Plays a transmission, joining it start_sec after it began."""
    asked = time.monotonic()
    data = await synthesize(text, voice, distance_nm=distance_nm)
    if start_sec > 0:
        start_sec += time.monotonic() - asked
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

_atis: tuple | None = None      # ((path, mtime), samples)

async def play_atis_stream(mp3_path: str, start_sec: float, silence_wait: float = 0.0,
                           distance_nm: float = 0.0):
    """Plays the cached ATIS from where the broadcast is now, pausing between repeats."""
    global _atis
    asked = time.monotonic()
    key = (mp3_path, os.path.getmtime(mp3_path))
    if _atis is None or _atis[0] != key:
        raw = await _decode(["-i", mp3_path], radio_fx=True)
        _atis = (key, raw)                     # cache raw (unframed) samples
    data = await asyncio.to_thread(_apply_radio_framing, _atis[1], True, distance_nm)
    offset = start_sec - silence_wait + (time.monotonic() - asked)
    if offset < 0:
        await asyncio.sleep(-offset)
        offset = 0.0
    source = receiver.play("atis", data, offset)
    try:
        await asyncio.sleep(max(0.0, len(data) / RATE - offset))
    finally:
        receiver.stop("atis", source)

if __name__ == "__main__":
    async def _demo():
        test_transmissions = [
            (
                "en-GB-RyanNeural",
                0.5,
                "Five X-Ray Zulu Victor Delta, Entebbe Ground, taxi to holding point Runway three five."
            ),
            (
                "en-ZA-LukeNeural",
                18.0,
                "Kajjansi traffic, Five X-Ray Golf Hotel Golf, two mile final Runway three two, Kajjansi."
            ),
            (
                "en-US-AndrewNeural",
                45.0,
                "Entebbe Approach, Ugandan Four Zero Two, fifty miles northeast, descending flight level one five zero."
            ),
        ]

        for voice, dist, line in test_transmissions:
            print(f"[{voice} | {dist} NM] Transmitting...")
            await play_radio_clip(line, voice=voice, distance_nm=dist)
            await asyncio.sleep(0.6)

    try:
        asyncio.run(_demo())
    except KeyboardInterrupt:
        print("\nStopped.")
