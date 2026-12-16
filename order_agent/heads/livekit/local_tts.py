"""Kokoro as a LiveKit TTS, spoken clause by clause (spec 011, research R11/R16).

Kokoro (kokoro-onnx, voice af_heart, as the Pipecat head) has no streaming input, so the TTS is not streaming and
LiveKit's tts.StreamAdapter feeds it. The adapter is given our clause tokenizer instead of its sentence tokenizer:
each sentence is synthesised in pieces split after , ; or : (heads/shared/clauses.py), with a short first piece, so
the first audio comes sooner (measured on this CPU: 4.1 s as one sentence, 0.7 s from its first clause). The
transcript still follows the LLM's text; only the synthesis is split.
"""

from __future__ import annotations

import contextlib
import os
import urllib.request
from pathlib import Path
from typing import Any

import numpy as np
from livekit import blingfire, rtc
from livekit.agents import tokenize, tts, utils
from livekit.agents.tokenize.tokenizer import TokenData
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, APIConnectOptions
from loguru import logger

from order_agent.heads.shared.clauses import split_clauses

SAMPLE_RATE = 24000  # Kokoro's output rate
VOICE = "af_heart"
LANG = "en-us"

# The Pipecat head's Kokoro files, so both heads share one download (pipecat/services/kokoro/tts.py).
KOKORO_CACHE_DIR = Path(os.path.expanduser("~/.cache/pipecat/kokoro-onnx"))
KOKORO_MODEL_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx"
KOKORO_VOICES_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin"

_KOKORO: dict[tuple[str, str], Any] = {}


def load_kokoro(model_path: Path | None = None, voices_path: Path | None = None) -> Any:
    """The Kokoro engine, loaded once per process; its two model files are downloaded on first use."""
    model_file = model_path or KOKORO_CACHE_DIR / "kokoro-v1.0.onnx"
    voices_file = voices_path or KOKORO_CACHE_DIR / "voices-v1.0.bin"
    key = (str(model_file), str(voices_file))
    if key not in _KOKORO:
        for url, dest in ((KOKORO_MODEL_URL, model_file), (KOKORO_VOICES_URL, voices_file)):
            if not dest.exists():
                _download(url, dest)
        from kokoro_onnx import Kokoro  # heavy: imported only when the engine is first loaded

        _KOKORO[key] = Kokoro(str(model_file), str(voices_file))
    return _KOKORO[key]


def _download(url: str, dest: Path) -> None:
    """Downloads to a temporary name beside ``dest`` and renames it when complete, so a failed download never
    leaves a half file under the real name (which the next start would take for the model)."""
    logger.info(f"Downloading {url} to {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".part")
    try:
        urllib.request.urlretrieve(url, partial)
        os.replace(partial, dest)
    finally:
        partial.unlink(missing_ok=True)


def _sentences(text: str) -> list[tuple[int, int]]:
    """Sentence spans, as LiveKit's own (blingfire) sentence tokenizer finds them."""
    if not text.strip():
        return []
    _, offsets = blingfire.text_to_sentences_with_offsets(text)
    return [(start, end) for start, end in offsets if text[start:end].strip()]


class ClauseTokenizer(tokenize.SentenceTokenizer):
    """A LiveKit sentence tokenizer whose tokens are our clauses: each sentence cut as split_clauses cuts it."""

    def tokenize(self, text: str, *, language: str | None = None) -> list[str]:
        return [piece for start, end in _sentences(text) for piece in split_clauses(text[start:end])]

    def stream(self, *, language: str | None = None) -> tokenize.SentenceStream:
        return _ClauseStream()


class _ClauseStream(tokenize.SentenceStream):
    """Sends on a sentence's clauses, all at once, as soon as the sentence is complete (another one has started,
    or the input is flushed): cutting a sentence before it is whole would cut it differently from split_clauses.
    The agent ends each TTS input after one sentence, so its clauses go out as soon as it arrives."""

    def __init__(self) -> None:
        super().__init__()
        self._buf = ""
        self._segment_id = utils.shortuuid()

    def _send(self, text: str) -> None:
        for piece in ClauseTokenizer().tokenize(text):
            self._event_ch.send_nowait(TokenData(segment_id=self._segment_id, token=piece))

    def push_text(self, text: str) -> None:
        self._check_not_closed()
        self._buf += text
        spans = _sentences(self._buf)
        if len(spans) > 1:
            last_start = spans[-1][0]
            self._send(self._buf[:last_start])
            self._buf = self._buf[last_start:]

    def flush(self) -> None:
        self._check_not_closed()
        self._send(self._buf)
        self._buf = ""
        self._segment_id = utils.shortuuid()

    def end_input(self) -> None:
        self.flush()
        self._do_close()

    async def aclose(self) -> None:
        self._do_close()


class KokoroTTS(tts.TTS):
    def __init__(self, *, kokoro: Any, voice: str = VOICE, lang: str = LANG, speed: float = 1.0) -> None:
        super().__init__(capabilities=tts.TTSCapabilities(streaming=False), sample_rate=SAMPLE_RATE, num_channels=1)
        self._kokoro = kokoro
        self._voice = voice
        self._lang = lang
        self._speed = speed

    @property
    def model(self) -> str:
        return "kokoro-v1.0"

    @property
    def provider(self) -> str:
        return "local"

    def synthesize(self, text: str, *, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS) -> tts.ChunkedStream:
        return _KokoroStream(tts=self, input_text=text, conn_options=conn_options)


class _KokoroStream(tts.ChunkedStream):
    def __init__(self, *, tts: KokoroTTS, input_text: str, conn_options: APIConnectOptions) -> None:
        super().__init__(tts=tts, input_text=input_text, conn_options=conn_options)
        self._kokoro_tts = tts

    async def _run(self, output_emitter: tts.AudioEmitter) -> None:
        voice = self._kokoro_tts
        output_emitter.initialize(request_id=utils.shortuuid(), sample_rate=SAMPLE_RATE, num_channels=1,
                                  mime_type="audio/pcm")
        stream = voice._kokoro.create_stream(self.input_text, voice=voice._voice, lang=voice._lang, speed=voice._speed)
        async with contextlib.aclosing(stream):  # an interrupted synthesis stops Kokoro's generator at once
            async for samples, _rate in stream:
                # clipped first: a sample just past full scale would wrap around to a loud click as int16
                output_emitter.push((np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16).tobytes())
        output_emitter.flush()


async def line_frames(kokoro: Any, text: str) -> list[rtc.AudioFrame]:
    """A fixed line as sound, made before it is needed: in short frames, so that it can be interrupted."""
    whole = await KokoroTTS(kokoro=kokoro).synthesize(text).collect()
    samples, step = np.frombuffer(whole.data, np.int16), SAMPLE_RATE // 20
    parts = [samples[start:start + step] for start in range(0, len(samples), step)]
    return [rtc.AudioFrame(part.tobytes(), SAMPLE_RATE, 1, len(part)) for part in parts]


def clause_tts(voice: tts.TTS) -> tts.StreamAdapter:
    """The TTS the session uses: the given non-streaming TTS fed clause by clause."""
    return tts.StreamAdapter(tts=voice, sentence_tokenizer=ClauseTokenizer())
