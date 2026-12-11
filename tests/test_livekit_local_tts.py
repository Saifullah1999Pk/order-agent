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
