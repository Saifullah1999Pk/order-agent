"""Speech to text: Groq's hosted Whisper first, local Whisper as a hedge (2026-12-06).

Why: Groq answered in 0.19 s against 0.58 s for local Whisper on the same 20 restaurant lines, with every amount
right (docs/superpowers/specs/2026-12-06-faster-replies-design.md). Local Whisper starts only when Groq has not
answered within the hedge delay or has failed, and whichever then answers first is used, so a Groq problem costs
at most the hedge delay, never the turn.
"""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable
from typing import Any

import numpy as np
from loguru import logger
from openai import AsyncOpenAI
from pipecat.audio.utils import pcm_to_wav
from pipecat.frames.frames import Frame, TranscriptionFrame
from pipecat.services.whisper.stt import Model, WhisperSTTService
from pipecat.utils.time import time_now_iso8601

from order_agent.config import Settings
from order_agent.model.brief import OrderBrief

GROQ_URL = "https://api.groq.com/openai/v1"
GROQ_STT_MODEL = "whisper-large-v3-turbo"
HEDGE_AFTER_SECS = 0.45
NO_SPEECH_PROB = 0.4  # local Whisper's default threshold


def _field(segment: Any, name: str) -> Any:
    return segment.get(name) if isinstance(segment, dict) else getattr(segment, name, None)


def speech_text(segments: Iterable[Any], threshold: float = NO_SPEECH_PROB) -> str:
    """The text of the segments that are probably speech, like local Whisper keeps them."""
    kept = [str(_field(s, "text") or "").strip() for s in segments if (_field(s, "no_speech_prob") or 0.0) < threshold]
    return " ".join(t for t in kept if t)


def stt_hint(brief: OrderBrief) -> str:
    """Words the speech recogniser should expect: the brief's items and substitutes, and how fees are said."""
    names = [n for line in brief.wanted for n in (line.item, *line.substitutes)]
    return f"Phone order: {', '.join(dict.fromkeys(names))}. Prices in Rs, delivery fee, tax, minimum order."


async def first_transcript(
    remote: Callable[[], Awaitable[str]],
    local: Callable[[], Awaitable[str]],
    hedge_after: float = HEDGE_AFTER_SECS,
) -> tuple[str, str]:
    """(text, source): the remote answer if it comes within hedge_after; otherwise whichever of remote and local
    answers first. Source is "groq", "local" or "none" (both failed)."""
    remote_task = asyncio.ensure_future(remote())
    done, _ = await asyncio.wait({remote_task}, timeout=hedge_after)
    if done and remote_task.exception() is None:
        return remote_task.result(), "groq"
    local_task = asyncio.ensure_future(local())
    pending = {remote_task, local_task}
    if remote_task.done():
        logger.warning(f"Groq speech to text failed ({remote_task.exception()!r}); using local Whisper")
        pending.discard(remote_task)
    while pending:
        done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if task.exception() is None:
                for other in pending:
                    other.cancel()  # local Whisper's thread runs to its end; its answer is just not used
                return task.result(), "groq" if task is remote_task else "local"
            logger.warning(f"Speech to text failed: {task.exception()!r}")
    return "", "none"


class HedgedWhisperSTTService(WhisperSTTService):
    """Local Whisper, asked only when Groq's hosted Whisper is slow or fails."""

    def __init__(self, *, groq_api_key: str, hint: str = "", hedge_after: float = HEDGE_AFTER_SECS, **kwargs) -> None:
        super().__init__(**kwargs)
        self._groq = AsyncOpenAI(api_key=groq_api_key, base_url=GROQ_URL, max_retries=0)
        self._hint = hint
        self._hedge_after = hedge_after

    async def _groq_text(self, audio: bytes) -> str:
        wav = pcm_to_wav(audio, self.segment_sample_rate)
        kwargs: dict[str, Any] = {"file": ("audio.wav", wav, "audio/wav"), "model": GROQ_STT_MODEL,
                                  "response_format": "verbose_json", "language": "en", "temperature": 0}
        if self._hint:
            kwargs["prompt"] = self._hint
        response = await self._groq.audio.transcriptions.create(**kwargs)
        return speech_text(getattr(response, "segments", None) or [], NO_SPEECH_PROB)

    async def _local_text(self, audio: bytes) -> str:
        if not self._model:
            raise RuntimeError("Whisper model not available")
        samples = np.frombuffer(audio, dtype=np.int16).astype(np.float32) / 32768.0
        model, language = self._model, self._settings.language

        def transcribe():
            segments, _ = model.transcribe(samples, language=language)
            return list(segments)

        return speech_text(await asyncio.to_thread(transcribe), NO_SPEECH_PROB)

    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame, None]:
        await self.start_processing_metrics()
        text, source = await first_transcript(lambda: self._groq_text(audio), lambda: self._local_text(audio), self._hedge_after)
        await self.stop_processing_metrics()
        if text:
            await self._handle_transcription(text, True, self._settings.language)
            logger.debug(f"Transcription ({source}): [{text}]")
            yield TranscriptionFrame(text, self._user_id, time_now_iso8601(), self._settings.language)


def build_stt(settings: Settings, brief: OrderBrief) -> WhisperSTTService:
    """Groq first with local Whisper as the hedge when a Groq key is set and the setting allows; else local only.
    Local Whisper "base" with int8 keeps CPU latency low; it stays loaded, so the hedge has no load delay."""
    local = {"device": "cpu", "compute_type": "int8", "settings": WhisperSTTService.Settings(model=Model.BASE.value)}
    if settings.stt == "groq" and settings.groq_api_key:
        return HedgedWhisperSTTService(groq_api_key=settings.groq_api_key, hint=stt_hint(brief), **local)
    return WhisperSTTService(**local)
