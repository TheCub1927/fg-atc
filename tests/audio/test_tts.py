"""Tests for audio/tts.py sentence splitting and audio handling."""
import asyncio
import shutil
import subprocess

import numpy as np
import pytest

from audio import tts


def test_split_single_sentence():
    assert tts._split_sentences("hello world") == ["hello world"]


def test_split_multiple_sentences():
    assert tts._split_sentences("First one. Second two! Third three?") == [
        "First one.", "Second two!", "Third three?",
    ]


def test_split_strips_whitespace():
    assert tts._split_sentences("  A.   B.  ") == ["A.", "B."]


def test_split_empty_returns_single():
    assert tts._split_sentences("") == [""]
    assert tts._split_sentences("   ") == [""]


def test_render_rejects_empty_audio(monkeypatch):
    async def instant_sleep(_seconds):
        return None

    class EmptyCommunicate:
        def __init__(self, *args, **kwargs):
            pass

        async def stream(self):
            if False:
                yield {}

    monkeypatch.setattr(tts.asyncio, "sleep", instant_sleep)
    monkeypatch.setattr(tts.edge_tts, "Communicate", EmptyCommunicate)
    with pytest.raises(RuntimeError, match="no audio"):
        asyncio.run(tts._render("hello", "voice"))


def test_play_clamps_negative_offset(monkeypatch):
    class FakeStream:
        def start(self):
            pass

    monkeypatch.setattr(tts.sd, "OutputStream", lambda **kwargs: FakeStream())
    monkeypatch.setattr(tts.receiver, "_stream", None)
    monkeypatch.setattr(tts.receiver, "_source", None)
    source = tts.receiver.play("test", np.zeros(100, dtype=np.int16), -1.0)
    assert source[2] == 0
    tts.receiver.stop("test", source)


def test_second_synthesis_uses_cache(monkeypatch):
    clips = dict(tts._clips)
    inflight = set(tts._inflight)
    calls = []

    async def fake_render(text, voice):
        calls.append((text, voice))
        await asyncio.sleep(0)
        return np.zeros(10, dtype=np.int16)

    monkeypatch.setattr(tts, "_render", fake_render)
    tts._clips.clear()
    tts._inflight.clear()
    try:
        async def scenario():
            first = await tts.synthesize("cached", "voice")
            second = await tts.synthesize("cached", "voice")
            assert len(first) == len(second) == 10
            assert len(calls) == 1

        asyncio.run(scenario())
    finally:
        tts._clips.clear()
        tts._clips.update(clips)
        tts._inflight.clear()
        tts._inflight.update(inflight)


def test_failed_clip_is_removed_and_exception_retrieved(monkeypatch):
    async def scenario():
        async def boom(text, voice):
            raise RuntimeError("synthesis failed")

        monkeypatch.setattr(tts, "_render", boom)
        tts._clips.clear()
        tts._inflight.clear()
        with pytest.raises(RuntimeError, match="synthesis failed"):
            await tts.synthesize("text", "voice")
        await asyncio.sleep(0)
        assert ("text", "voice") not in tts._clips
        assert tts._inflight == set()

    asyncio.run(scenario())


def test_decode_reads_mp3_from_pipe_and_file(tmp_path):
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is required to decode audio")

    mp3 = tmp_path / "clip.mp3"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.2",
         "-codec:a", "libmp3lame", "-y", str(mp3)],
        check=True,
    )
    data = mp3.read_bytes()

    async def scenario():
        from_pipe = await tts._decode(["-i", "pipe:0"], data)
        from_file = await tts._decode(["-i", str(mp3)])
        # ffmpeg may pad/trim the tail slightly differently for pipe vs file input
        for samples in (from_pipe, from_file):
            assert 0.15 * tts.RATE < len(samples) < 0.25 * tts.RATE
        assert abs(len(from_pipe) - len(from_file)) < 0.05 * tts.RATE

    asyncio.run(scenario())


def test_play_atis_waits_out_silence_then_joins(monkeypatch):
    async def scenario():
        async def fake_decode(args, data=None):
            return np.zeros(24000 // 5, dtype=np.int16)      # 0.2 s clip

        played = []

        class FakeSource:
            pass

        monkeypatch.setattr(tts, "_decode", fake_decode)
        monkeypatch.setattr(tts.os.path, "getmtime", lambda path: 0.0)
        monkeypatch.setattr(tts.receiver, "play", lambda owner, data, offset=0.0, loop_sec=None:
                            played.append(offset) or FakeSource())
        monkeypatch.setattr(tts.receiver, "stop", lambda *args, **kwargs: None)

        async def instant_sleep(_seconds):
            return None

        monkeypatch.setattr(tts.asyncio, "sleep", instant_sleep)
        monkeypatch.setattr(tts, "_atis", None)

        await tts.play_atis_stream("fake.mp3", 0.0, silence_wait=0.5)
        assert played[-1] == 0.0

        await tts.play_atis_stream("fake.mp3", 0.1)
        assert played[-1] == pytest.approx(0.1, abs=0.02)

    asyncio.run(scenario())