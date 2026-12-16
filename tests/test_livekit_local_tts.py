"""Kokoro as a LiveKit TTS and our clause split as its tokenizer (spec 011 T035, research R11/R16), with a fake
Kokoro stream."""

import numpy as np
from livekit.agents import tts

from order_agent.heads.livekit.local_tts import SAMPLE_RATE, ClauseTokenizer, KokoroTTS, clause_tts
from order_agent.heads.shared.clauses import split_clauses


class FakeKokoro:
    """kokoro_onnx.Kokoro.create_stream's shape: an async iterator of (float samples in [-1, 1], sample rate)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def create_stream(self, text, **kwargs):
        self.calls.append((text, kwargs))

        async def chunks():
            yield np.array([0.0, 0.5, -0.5, 1.0], dtype=np.float32), SAMPLE_RATE
            yield np.array([0.25] * 4, dtype=np.float32), SAMPLE_RATE

        return chunks()


def test_capabilities_24k_non_streaming():
    voice = KokoroTTS(kokoro=FakeKokoro())
    assert voice.capabilities.streaming is False
    assert voice.sample_rate == 24000 and voice.num_channels == 1


async def test_pushes_int16_pcm_from_kokoro_stream():
    kokoro = FakeKokoro()
    voice = KokoroTTS(kokoro=kokoro)
    frames = [ev.frame async for ev in voice.synthesize("Two chicken biryani, please.")]
    pcm = np.concatenate([np.frombuffer(f.data, dtype=np.int16) for f in frames])
    expected = (np.array([0.0, 0.5, -0.5, 1.0] + [0.25] * 4) * 32767).astype(np.int16)
    assert np.array_equal(pcm[: len(expected)], expected)
    assert not pcm[len(expected):].any()  # only padding of the last frame after the audio
    assert all(f.sample_rate == SAMPLE_RATE for f in frames)
    assert kokoro.calls == [("Two chicken biryani, please.", {"voice": "af_heart", "lang": "en-us", "speed": 1.0})]


async def test_clause_tokenizer_matches_split_clauses():
    tokenizer = ClauseTokenizer()
    for sentence in ("Yes, two chicken biryani, one raita, and a mint lassi, delivered to House 12, please.",
                     "Okay.", "Hello there", "The total is Rs 1,950; delivery by 9 pm: thank you."):
        assert tokenizer.tokenize(sentence) == split_clauses(sentence)
    two = "Sure, that works for me. And the total, please, is what?"
    assert tokenizer.tokenize(two) == split_clauses("Sure, that works for me.") + split_clauses("And the total, please, is what?")
    stream = tokenizer.stream()  # the stream LiveKit's TTS adapter reads gives the same pieces
    stream.push_text(two)
    stream.end_input()
    assert [t.token async for t in stream] == tokenizer.tokenize(two)
    adapter = clause_tts(KokoroTTS(kokoro=FakeKokoro()))
    assert isinstance(adapter, tts.StreamAdapter) and adapter._sentence_tokenizer is not None
    assert isinstance(adapter._sentence_tokenizer, ClauseTokenizer)


# --- batch 5 review


class OverdriveKokoro:
    def create_stream(self, text, **kwargs):
        async def chunks():
            yield np.array([1.5, -1.5, 1.0, -1.0], dtype=np.float32), SAMPLE_RATE

        return chunks()


async def test_samples_outside_the_range_are_clipped_not_wrapped():
    frames = [ev.frame async for ev in KokoroTTS(kokoro=OverdriveKokoro()).synthesize("Loud.")]
    pcm = np.concatenate([np.frombuffer(f.data, dtype=np.int16) for f in frames])[:4]
    assert list(pcm) == [32767, -32767, 32767, -32767]


async def test_cancelled_synthesis_closes_the_kokoro_stream():
    import asyncio

    closed = []
    started = asyncio.Event()

    class SlowKokoro:
        def create_stream(self, text, **kwargs):
            async def chunks():
                try:
                    yield np.zeros(4, dtype=np.float32), SAMPLE_RATE
                    started.set()
                    await asyncio.Event().wait()  # the caller interrupts before the rest is ready
                    yield np.zeros(4, dtype=np.float32), SAMPLE_RATE
                finally:
                    closed.append(True)

            return chunks()

    stream = KokoroTTS(kokoro=SlowKokoro()).synthesize("A long sentence.")  # its _run starts at once
    await asyncio.wait_for(started.wait(), 2)
    await stream.aclose()  # cancels _run and waits for it to return
    # Right away, with no event-loop turn in between: without aclosing the generator's finally would only run
    # later, when the loop's async-generator finalizer gets to it.
    assert closed == [True]


async def test_a_run_that_stops_between_chunks_closes_the_kokoro_stream_at_once():
    """The generator is parked at a yield when _run stops (here the emitter fails; LiveKit's own cancellation lands
    in the generator's await instead and closes it anyway): aclosing must close it before _run returns."""
    import asyncio

    closed = []

    class ChunkyKokoro:
        def create_stream(self, text, **kwargs):
            async def chunks():
                try:
                    for _ in range(3):
                        yield np.zeros(4, dtype=np.float32), SAMPLE_RATE
                finally:
                    closed.append(True)

            return chunks()

    class FailingEmitter:
        def initialize(self, **kwargs):
            pass

        def push(self, data):
            raise RuntimeError("the output went away")

        def flush(self):
            pass

    stream = KokoroTTS(kokoro=ChunkyKokoro()).synthesize("A long sentence.")
    await stream.aclose()  # its own run, started at once, is not the one under test
    closed.clear()
    run = asyncio.ensure_future(stream._run(FailingEmitter()))
    await asyncio.gather(run, return_exceptions=True)
    assert isinstance(run.exception(), RuntimeError)
    assert closed == [True]  # no event-loop turn since _run returned


def test_model_download_is_written_under_a_temp_name_then_renamed(tmp_path, monkeypatch):
    import sys
    import types

    from order_agent.heads.livekit import local_tts

    seen = []

    def failing_retrieve(url, dest):
        seen.append(dest)
        with open(dest, "wb") as f:
            f.write(b"half a file")
        raise OSError("connection reset")

    monkeypatch.setattr(local_tts.urllib.request, "urlretrieve", failing_retrieve)
    model, voices = tmp_path / "kokoro-v1.0.onnx", tmp_path / "voices-v1.0.bin"
    try:
        local_tts.load_kokoro(model, voices)
    except OSError:
        pass
    assert not model.exists()  # no corrupt half file under the real name, so the next start downloads again
    assert seen and all(str(p) != str(model) for p in seen)

    def good_retrieve(url, dest):
        with open(dest, "wb") as f:
            f.write(b"model bytes")

    monkeypatch.setattr(local_tts.urllib.request, "urlretrieve", good_retrieve)
    fake = types.ModuleType("kokoro_onnx")
    fake.Kokoro = lambda m, v: ("kokoro", m, v)
    monkeypatch.setitem(sys.modules, "kokoro_onnx", fake)
    assert local_tts.load_kokoro(model, voices)[0] == "kokoro"
    assert model.read_bytes() == b"model bytes" and voices.read_bytes() == b"model bytes"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["kokoro-v1.0.onnx", "voices-v1.0.bin"]  # no temp left


async def test_a_line_made_beforehand_is_the_voices_own_sound_in_short_frames():
    from order_agent.heads.livekit.local_tts import line_frames

    frames = await line_frames(FakeKokoro(), "Hello there. How can I help you?")
    assert all(f.sample_rate == SAMPLE_RATE and f.duration <= 0.1 for f in frames)
    assert sum(f.duration for f in frames) > 0
