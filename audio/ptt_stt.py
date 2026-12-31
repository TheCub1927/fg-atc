import os
import re
import tempfile
import threading
import time
from difflib import SequenceMatcher

import numpy as np
import sounddevice as sd
from groq import Groq
from pynput import keyboard
from scipy.io.wavfile import write

from airports.database import get_nearby_airport_names
from atc_engine.rules import classify
from audio.radio_bus import FrequencyBus
from config import cfg
from flightgear.models import AircraftContext

_client: Groq | None = None

def _get_client() -> Groq:
    global _client
    if _client is None:
        if not cfg.groq_api_key:
            raise RuntimeError("GROQ_API_KEY is not set in environment or .env")
        _client = Groq(api_key=cfg.groq_api_key)
    return _client

def _resolve_pynput_key(key_name: str) -> keyboard.Key | keyboard.KeyCode:
    normalized = key_name.strip().lower()
    if hasattr(keyboard.Key, normalized):
        return getattr(keyboard.Key, normalized)
    if len(normalized) == 1:
        return keyboard.KeyCode.from_char(normalized)
    print(f"[PTT Warning] Unknown ptt_key '{key_name}', falling back to 'ctrl_r'")
    return keyboard.Key.ctrl_r


class _PTTListener:
    def __init__(self, key_name: str):
        self.pressed = threading.Event()
        self._target = _resolve_pynput_key(key_name)
        self._listener = keyboard.Listener(
            on_press=self._on_press,
            on_release=self._on_release,
        )
        self._listener.daemon = True
        self._listener.start()

    def _on_press(self, key: keyboard.Key | keyboard.KeyCode | None) -> None:
        if key == self._target:
            self.pressed.set()

    def _on_release(self, key: keyboard.Key | keyboard.KeyCode | None) -> None:
        if key == self._target:
            self.pressed.clear()


_ptt: _PTTListener | None = None

def _get_ptt() -> _PTTListener:
    global _ptt
    if _ptt is None:
        _ptt = _PTTListener(cfg.audio.ptt_key)
    return _ptt

POST_PROCESS_MODEL = cfg.models.stt_cleanup

AVIATION_FIXES = [
    (r"\b(a fair|a fire|i fair|eye far|rfr)\s+clearance\b", "IFR clearance"),
    (r"\brequest\s+(a fair|a fire|i fair|eye far|rfr)\b", "request IFR"),
    (r"\brattitude\b", "altitude"),
    (r"\b(houtlin\s+shah|holding\s+shah|holding\s+shore)\b", "holding short"),
    (r"\brenway\b", "runway"),
    (r"\b(q\s*and\s*h|qnh)\b", "QNH"),
    (r"\bwhere\s+they\s+information\b", "weather information"),
]

SPOKEN_DIGITS = {
    "zero": "0",
    "one": "1", "won": "1",
    "two": "2", "to": "2", "too": "2", "atu": "2",
    "three": "3", "tree": "3",
    "four": "4", "for": "4", "fower": "4",
    "five": "5", "fife": "5",
    "six": "6",
    "seven": "7",
    "eight": "8", "ate": "8",
    "nine": "9", "niner": "9",
}


def _normalize_squawk_digits(text: str) -> str:
    def _repl(match):
        raw_seq = match.group(1)
        # Whisper turns a fast spoken "two" ("tuh") between digits into a hyphen (e.g. "45-7" -> "4527")
        raw_seq = re.sub(r"(?<=\d)\s*[-–]\s*(?=\d)", " two ", raw_seq)
        tokens: list[str] = re.findall(r"[a-zA-Z]+|\d", raw_seq)
        digits = "".join(SPOKEN_DIGITS.get(t.lower(), t) for t in tokens)
        return f"squawk {digits}"

    return re.sub(
        r"\bsquawk\s+((?:(?:zero|oh|one|won|two|to|too|three|tree|four|for|fower|five|fife|six|seven|eight|ate|nine|niner|\d)\s*[-–]?\s*){1,4})",
        _repl,
        text,
        flags=re.IGNORECASE,
    )


def _normalize_phonetic_tokens(text: str) -> str:
    """Standardizes phonetic variants so fuzzy matching works reliably across any callsign."""
    replacements = {
        "niner": "nine", "naina": "nine", "9": "nine",
        "to": "two", "too": "two", "2": "two",
        "tree": "three", "3": "three",
        "for": "four", "fower": "four", "4": "four", "fire": "four",
        "fife": "five", "5": "five",
        "ate": "eight", "8": "eight",
        "0": "zero",
        "x-ray": "xray", "x ray": "xray",
    }
    words: list[str] = re.findall(r"[a-z0-9-]+", text.lower())
    return " ".join(replacements.get(w, w) for w in words)


def _match_any_callsign(text: str, phonetic_cs: str, threshold: float = 0.65) -> str:
    """Dynamically finds and repairs any mangled phonetic callsign using a sliding window."""
    if not phonetic_cs:
        return text

    target_norm = _normalize_phonetic_tokens(phonetic_cs)
    target_len = len(target_norm.split())
    if target_len == 0:
        return text

    words = text.split()
    if len(words) < max(2, target_len - 1):
        return text

    best_ratio = 0.0
    best_span = None

    # Check windows of size target_len - 1, target_len, and target_len + 1
    for win_size in range(max(2, target_len - 1), target_len + 2):
        if win_size > len(words):
            continue
        for i in range(len(words) - win_size + 1):
            candidate = " ".join(words[i : i + win_size])
            cand_norm = _normalize_phonetic_tokens(candidate)
            ratio = SequenceMatcher(None, cand_norm, target_norm).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best_span = (i, i + win_size)

    if best_ratio >= threshold and best_span:
        start, end = best_span
        # Preserve trailing punctuation if attached to the last matched word
        trailing_punct = ""
        punct_match = re.search(r"([.,?!]+)$", words[end - 1])
        if punct_match:
            trailing_punct = punct_match.group(1)
        words[start:end] = [phonetic_cs + trailing_punct]
        return " ".join(words)

    return text


def _llm_fix_atc_phraseology(text: str, ctx_hint: AircraftContext, nearby_airports: str) -> str:
    """Uses a fast Groq LLM to repair phonetic number and callsign errors."""
    system_prompt = (
        "You are an aviation ATC speech-to-text post-processor. "
        "Fix phonetic transcription errors in the pilot's radio transmission using the provided context.\n"
        "Critical Rules:\n"
        "1. Fix Whisper number mangling: Whisper often turns spoken 'two' ('tuh') into 'to', '-', or drops it "
        "(e.g., 'squawk to 0 4 5' -> 'squawk 2045', 'squawk 45-7' -> 'squawk 4527', 'runway to tree' -> 'runway 23').\n"
        "2. Transponder squawk codes are 4 digits using ONLY octal digits 0-7.\n"
        "3. Normalize any mangled attempt at the Aircraft Callsign to match the exact provided Callsign.\n"
        "4. Preserve the pilot's exact intent. Output ONLY the corrected transcript text with no quotes or filler.\n"
    )

    user_prompt = (
        f"Context:\n"
        f"- Aircraft Callsign: {ctx_hint.phonetic_callsign}\n"
        f"- Current Airport: {ctx_hint.airport_name}\n"
        f"- Nearby Airports: {nearby_airports}\n\n"
        f"Raw Transcript: {text}"
    )

    client = _get_client()
    try:
        response = client.chat.completions.create(
            model=POST_PROCESS_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.0,
            max_tokens=150,
            timeout=2.5,
        )
        cleaned = (response.choices[0].message.content or "").strip()
        if cleaned and len(cleaned) <= len(text) * 2 + 20:
            return cleaned
    except Exception as e:
        print(f"[STT LLM Warning]: {e}")

    return text


def _clean_aviation_transcript(text: str, ctx_hint: AircraftContext, nearby_airports: str) -> str:
    cleaned = text
    for pattern, replacement in AVIATION_FIXES:
        cleaned = re.sub(pattern, replacement, cleaned, flags=re.IGNORECASE)
    cleaned = _match_any_callsign(cleaned, ctx_hint.phonetic_callsign)
    cleaned = _normalize_squawk_digits(cleaned)
    if classify(cleaned):
        return cleaned
    return _llm_fix_atc_phraseology(cleaned, ctx_hint, nearby_airports)


def _is_garbage_transcript(text: str) -> bool:
    if not text or len(text.strip()) < 2:
        return True
    return sum(1 for ch in text if ord(ch) > 127) > 0

def record_and_transcribe(ctx_hint: AircraftContext, radio_bus: FrequencyBus) -> str:
    ptt = _get_ptt()
    print(f"\n[READY] Hold '{cfg.audio.ptt_key}' to talk...")

    # Block efficiently until PTT is pressed (zero CPU spin, zero device scanning)
    ptt.pressed.wait()
    radio_bus.set_user_tx(transmitting=True)

    print("[TRANSMITTING] Listening...")
    audio_chunks: list[np.ndarray] = []

    def callback(indata, frames, time_info, status):
        audio_chunks.append(indata.copy())

    try:
        with sd.InputStream(
            samplerate=cfg.audio.sample_rate,
            device=cfg.audio.input_device,
            channels=1,
            callback=callback,
        ):
            while ptt.pressed.is_set():
                time.sleep(0.02)
    finally:
        radio_bus.set_user_tx(False)

    print("[PROCESSING] Transcribing via Groq...")
    audio_data = np.concatenate(audio_chunks, axis=0)
    rms = float(np.sqrt(np.mean(np.square(audio_data))))
    if len(audio_data) < int(cfg.audio.sample_rate * cfg.audio.min_duration) or rms < cfg.audio.min_rms:
        return ""

    # Prevent boosting pure background hiss if the user didn't speak loudly enough
    peak = float(np.max(np.abs(audio_data)))
    if 0.02 < peak < 0.7:
        audio_data = (audio_data / peak) * 0.7

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp_path = tmp.name
        write(tmp_path, cfg.audio.sample_rate, (audio_data * 32767).astype(np.int16))

    nearby = get_nearby_airport_names(round(ctx_hint.sim.lat, 1), round(ctx_hint.sim.lon, 1))
    nearby_str = ", ".join(nearby[:25]) if nearby else ""

    # Prime Whisper with digit-by-digit examples so it outputs "2" instead of "to" or "-"
    whisper_prompt = (
        f"ATC radio: {ctx_hint.phonetic_callsign}, {ctx_hint.airport_name}, {nearby_str}. "
        f"runway {', runway '.join(str(r['id']) for r in ctx_hint.runways)}, squawk 2045, squawk 4527, "
        f"altitude 5200, heading 270, QNH 1013. "
    )

    client = _get_client()
    try:
        with open(tmp_path, "rb") as audio_file:
            transcription = client.audio.transcriptions.create(
                file=(tmp_path, audio_file.read()),
                model=cfg.models.stt,
                language="en",
                temperature=0.0,
                prompt=whisper_prompt,
            )
        raw_text = transcription.text.strip()
        if _is_garbage_transcript(raw_text):
            print("[STT]: (Unclear audio — ignored)")
            return ""
        transcript = _clean_aviation_transcript(raw_text, ctx_hint, nearby_str)
        print(f"[PILOT]: {transcript}")
        return transcript
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

if __name__ == "__main__":
    import time
    import numpy as np
    from scipy.io.wavfile import write

    print(f"Using device: {cfg.audio.input_device}, rate: {cfg.audio.sample_rate}")
    duration = 3.0
    print(f"Recording {duration}s... speak now")
    audio = sd.rec(int(duration * cfg.audio.sample_rate),
                   samplerate=cfg.audio.sample_rate, channels=1,
                   device=cfg.audio.input_device, dtype="float32")
    sd.wait()
    rms = float(np.sqrt(np.mean(audio ** 2)))
    print(f"RMS: {rms:.5f} (min_rms={cfg.audio.min_rms})")
    out = "/tmp/kilo/test_mic.wav"
    write(out, cfg.audio.sample_rate, (audio * 32767).astype(np.int16))
    print(f"Saved {out}")