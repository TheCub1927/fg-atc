import asyncio
import random
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from audio.tts import RATE, receiver, synthesize
from config import cfg


# how long the controller checks things before answering an AI pilot's request (readbacks aren't delayed)
THINK_SEC = (4.0, 8.0)


@dataclass
class LiveTransmission:
    frequency_mhz: float
    callsign: str
    sender_type: str        # "ATC" | "AI_PILOT"
    text: str
    voice_id: str
    started_at: float
    duration_sec: float


class FrequencyBus:
    def __init__(self, play_clip_fn, stop_clip_fn):
        self._locks: dict[str, asyncio.Lock] = {}
        self.active_tx: dict[str, LiveTransmission] = {}
        self._play_clip = play_clip_fn
        self._stop_clip = stop_clip_fn
        self.user_transmitting = False
        self._held: dict[str, float] = {}     # frequency kept clear for the user until this time
        self._turns: dict[str, asyncio.Lock] = {}    # one AI exchange at a time per frequency
        self._asked: dict[str, float] = {}           # AI callsign -> when its unanswered request ended
        self._current_tuned_mhz: float | None = None
        self._playback_task: asyncio.Task | None = None

    def _key(self, freq_mhz: float) -> str:
        return f"{freq_mhz:.3f}"

    def _get_lock(self, freq_mhz: float) -> asyncio.Lock:
        k = self._key(freq_mhz)
        if k not in self._locks:
            self._locks[k] = asyncio.Lock()
        return self._locks[k]

    def hold(self, freq_mhz: float, seconds: float):
        self._held[self._key(freq_mhz)] = time.monotonic() + seconds

    def release(self, freq_mhz: float):
        self._held.pop(self._key(freq_mhz), None)

    @asynccontextmanager
    async def _airtime(self, freq_mhz: float):
        """The frequency, once the user isn't in the middle of a conversation on it."""
        k, lock = self._key(freq_mhz), self._get_lock(freq_mhz)
        while True:
            while time.monotonic() < self._held.get(k, 0.0):
                await asyncio.sleep(0.1)
            await lock.acquire()
            if time.monotonic() >= self._held.get(k, 0.0):
                break
            lock.release()
        try:
            yield
        finally:
            lock.release()

    def estimate_duration(self, text: str) -> float:
        words = max(1, len(text.split()))
        return max(1.2, words / cfg.traffic.speech_words_per_sec)

    async def _stop_playback(self):
        """Cancel the running _play_clip task (if any) and stop the audio process."""
        task = self._playback_task
        self._playback_task = None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await self._stop_clip()

    async def _start_playback(self, text: str, voice_id: str, start_sec: float, show_subtitle: bool):
        """Stop any existing playback, then start and track the new playback task."""
        await self._stop_playback()
        self._playback_task = asyncio.create_task(
            self._play_clip(text, voice_id, start_sec=start_sec, show_subtitle=show_subtitle)
        )

    async def on_frequency_changed(self, new_mhz: float | None, radio_powered: bool):
        tuned = new_mhz if radio_powered else None
        if tuned == self._current_tuned_mhz:
            return
        self._current_tuned_mhz = tuned
        await self._stop_playback()  # <-- 2. Cancels task + calls _stop_clip()

        if not radio_powered or new_mhz is None:
            return

        tx = self.active_tx.get(self._key(new_mhz))
        if tx:
            elapsed = time.monotonic() - tx.started_at
            remaining = tx.duration_sec - elapsed
            if remaining > cfg.traffic.min_join_remaining_sec:
                # <-- 3. Track the tune-in task
                await self._start_playback(
                    tx.text, tx.voice_id, start_sec=elapsed, show_subtitle=(tx.sender_type == "ATC")
                )

    async def broadcast(self, freq_mhz: float, callsign: str, sender_type: str, text: str, voice_id: str,
                        to_user: bool = False):
        """to_user: a call to the player, which jumps the hold and then waits for the readback."""
        async with (self._get_lock(freq_mhz) if to_user else self._airtime(freq_mhz)):
            await self._transmit(freq_mhz, callsign, sender_type, text, voice_id)
            if to_user:
                self.hold(freq_mhz, 9.0)

    async def exchange(self, freq_mhz: float, messages: list[tuple[str, str, str, str]], about: str = ""):
        """An AI aircraft's call, reply and readback. `about` is that aircraft's callsign.

        The frequency stays free while the controller is thinking, so the user can be answered then.
        """
        for _, _, text, voice in messages:                  # render ahead so replies don't lag
            asyncio.create_task(synthesize(text, voice)).add_done_callback(
                lambda t: t.cancelled() or t.exception())
        is_request = messages[0][1] == "AI_PILOT"
        async with self._turns.setdefault(self._key(freq_mhz), asyncio.Lock()):
            rest = list(messages)
            while rest:
                if rest[0][1] == "ATC" and about in self._asked:
                    ready_at = self._asked.pop(about) + random.uniform(*THINK_SEC)
                    await asyncio.sleep(max(0.0, ready_at - time.monotonic()))
                async with self._airtime(freq_mhz):
                    while rest:
                        message = rest.pop(0)
                        await self._transmit(freq_mhz, *message)
                        if is_request and message[1] == "AI_PILOT":
                            is_request = False              # later pilot lines are readbacks
                            self._asked[about] = time.monotonic()
                            break                           # let go of the frequency before replying

    async def _transmit(self, freq_mhz: float, callsign: str, sender_type: str, text: str, voice_id: str):
        k = self._key(freq_mhz)
        # synthesize before keying the mic, so the clock starts when the sound does
        try:
            dur = len(await synthesize(text, voice_id)) / RATE
            have_audio = True
        except Exception as e:
            print(f"[TTS Warning]: {e}")
            dur, have_audio = self.estimate_duration(text), False

        while self.user_transmitting:
            await asyncio.sleep(0.1)

        tx = LiveTransmission(
            frequency_mhz=freq_mhz,
            callsign=callsign,
            sender_type=sender_type,
            text=text,
            voice_id=voice_id,
            started_at=time.monotonic(),
            duration_sec=dur,
        )
        self.active_tx[k] = tx
        print(f"[{k} MHz | {callsign}]: {text}")

        try:
            is_listening = (
                self._current_tuned_mhz is not None
                and abs(self._current_tuned_mhz - freq_mhz) <= cfg.flightgear.freq_tolerance
            )
            if is_listening and have_audio:
                # <-- 4. Track the broadcast task
                await self._start_playback(
                    text, voice_id, start_sec=0.0, show_subtitle=(sender_type == "ATC")
                )
            await asyncio.sleep(dur)
        finally:
            self.active_tx.pop(k, None)
            await asyncio.sleep(cfg.traffic.mic_release_pause_sec)

    def set_user_tx(self, transmitting: bool):
        self.user_transmitting = transmitting
        receiver.muted = transmitting
        if self._current_tuned_mhz is not None:
            self.hold(self._current_tuned_mhz, 60.0 if transmitting else 10.0)   # 10 s to get a reply
