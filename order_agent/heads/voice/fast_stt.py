"""Speech to text: Groq's hosted Whisper first, local Whisper as a hedge (2026-12-06).

Why: Groq answered in 0.19 s against 0.58 s for local Whisper on the same 20 restaurant lines, with every amount
right (docs/superpowers/specs/2026-12-06-faster-replies-design.md). Local Whisper starts only when Groq has not
answered within the hedge delay or has failed, and whichever then answers first is used, so a Groq problem costs
at most the hedge delay, never the turn.
"""

import asyncio
import re
import wave
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
from loguru import logger
from openai import AsyncOpenAI
from pipecat.audio.utils import pcm_to_wav
from pipecat.frames.frames import Frame, TranscriptionFrame
from pipecat.services.whisper.stt import WhisperSTTService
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

    def __init__(self, *, groq_api_key: str, hedge_after: float = HEDGE_AFTER_SECS, **kwargs) -> None:
        super().__init__(**kwargs)
        self._groq = AsyncOpenAI(api_key=groq_api_key, base_url=GROQ_URL, max_retries=0)
        self._hedge_after = hedge_after

    async def _groq_text(self, audio: bytes) -> str:
        # No hint prompt: in Saif's browser call (2026-12-06) Whisper returned the hint itself for lines starting
        # "There's ...", so the bot never heard the answer. Item names are left to the model and the rules.
        wav = pcm_to_wav(audio, self.segment_sample_rate)
        response = await self._groq.audio.transcriptions.create(
            file=("audio.wav", wav, "audio/wav"), model=GROQ_STT_MODEL, response_format="verbose_json",
            language="en", temperature=0)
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


def stt_hint(brief: OrderBrief, menu_names: list[str] | None = None) -> str:
    """The local Whisper prompt: only item names (Saif's recordings, 2026-12-06: "cry" and "pull out" for karahi and
    pulao without it, right with it; no fee or "Rs" words, which the Groq hint had and got echoed back). The names are
    the restaurant menu's when given (menu mode has no wanted lines before a plan), else the brief's items and
    substitutes. Parenthesised sizes like "(half)" are dropped to keep plain words."""
    if menu_names is not None:
        names = [re.sub(r"\s+", " ", re.sub(r"\([^)]*\)", " ", n)).strip() for n in menu_names]
    else:
        names = [n for line in brief.wanted for n in (line.item, *line.substitutes)]
    unique = list(dict.fromkeys(n for n in names if n))
    return f"Restaurant order: {', '.join(unique)}." if unique else "Restaurant order."


_HINT_PREFIX = re.compile(r"\brestaurant\s+order\b")




def echoes_hint(text: str, hint: str, menu: bool = False) -> bool:
    """Whether a transcript is only the hint coming back (four or more words, nearly all of them hint words). With a
    menu hint, a restaurant naming a few of its dishes is all hint words too (final review: "Chicken tikka, malai
    boti, mutton seekh kabab." was dropped), so it is an echo only when it also has the hint's "restaurant order"
    prefix or reproduces at least 70% of the hint's distinct words."""
    hint_words = set(re.findall(r"[a-z]+", hint.lower()))
    words = re.findall(r"[a-z]+", text.lower())
    if not (len(words) >= 4 and sum(w in hint_words for w in words) >= 0.9 * len(words)):
        return False
    if not menu:
        return True
    return bool(_HINT_PREFIX.search(" ".join(words))) or len(hint_words & set(words)) >= 0.7 * len(hint_words)


# What Whisper writes for silence or noise, learned from video captions (Saif's live call 20261210-141442: "Thank you
# for watching, please subscribe to my channel ..." after the restaurant's last line). A transcript is dropped only
# when it is made of these and filler words, so a real "Thank you, your order is confirmed." is kept.
_PHANTOMS = re.compile(r"\b(?:" + "|".join((
    r"thank(?:s| you)(?: so much| very much)? for watching",
    r"(?:please )?(?:like and )?subscribe(?: to (?:my|our|the) channel)?",
    r"(?:if you )?(?:like|liked|enjoyed) (?:this|the) video",
    r"(?:don'?t forget to )?(?:press|hit|click|ring|smash) the (?:bell|notification bell)(?: icon| button)?",
    r"(?:to )?get notifications?(?: (?:of|for|about))?(?: all)?(?: (?:my|our))?(?: (?:latest|new))?(?: (?:updates|videos))?",
    r"see you (?:in the |guys in the )?next (?:video|time|one)",
)) + r")\b")
_PHANTOM_FILLERS = {"and", "also", "so", "please", "oh", "okay", "ok", "guys", "everyone", "bye", "thank", "thanks", "you",
                    "don't", "dont", "forget", "to"}


def is_whisper_phantom(text: str) -> bool:
    """Whether a transcript is only Whisper's silence phantoms ("Thank you for watching", "please subscribe", ...)
    with filler words, and not something the restaurant said."""
    words = re.sub(r"[^a-z' ]+", " ", text.lower().replace("\u2019", "'"))
    rest, found = _PHANTOMS.subn(" ", " ".join(words.split()))
    return found > 0 and all(w in _PHANTOM_FILLERS for w in rest.split())


def build_stt(settings: Settings, brief: OrderBrief, menu_names: list[str] | None = None) -> WhisperSTTService:
    """Local Whisper (settings.whisper_model, "small" by default, int8 on the CPU) with item names (the menu's when
    given, else the brief's) as its prompt; or, with ORDER_AGENT_STT=groq and a Groq key, Groq first with local Whisper (no prompt) as the hedge."""
    local = {"device": "cpu", "compute_type": "int8"}
    if settings.save_audio:
        local["save_dir"] = settings.save_audio
    if settings.stt == "groq" and settings.groq_api_key:
        cls = RecordingHedgedWhisperSTTService if settings.save_audio else HedgedWhisperSTTService
        return cls(groq_api_key=settings.groq_api_key, settings=WhisperSTTService.Settings(model=settings.whisper_model), **local)
    hint = stt_hint(brief, menu_names)
    cls = RecordingLocalWhisperSTTService if settings.save_audio else LocalWhisperSTTService
    return cls(hint=hint, menu=menu_names is not None,
               settings=WhisperSTTService.Settings(model=settings.whisper_model, initial_prompt=hint), **local)


class DropsEchoedHint:
    """Drops a transcript that is only the prompt coming back, or only a Whisper silence phantom, so the bot never
    hears words nobody said."""

    def __init__(self, *, hint: str, menu: bool = False, **kwargs) -> None:
        super().__init__(**kwargs)
        self._hint = hint
        self._menu = menu  # a menu hint (menu mode) uses the stricter echo test

    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame, None]:
        async for frame in super().run_stt(audio):
            if isinstance(frame, TranscriptionFrame) and echoes_hint(frame.text, self._hint, self._menu):
                logger.warning(f"Dropped a transcript that only echoes the prompt: {frame.text!r}")
                continue
            if isinstance(frame, TranscriptionFrame) and is_whisper_phantom(frame.text):
                logger.warning(f"Dropped a transcript that is only a Whisper silence phantom: {frame.text!r}")
                continue
            yield frame


class LocalWhisperSTTService(DropsEchoedHint, WhisperSTTService):
    pass


class SavesSegments:
    """Saves every segment the bot hears as a 16-bit WAV plus what was heard (.txt), to compare recognisers on a real
    caller's voice (Saif's third browser call, 2026-12-06). Files stay on this PC; recordings/ is git-ignored."""

    def __init__(self, *, save_dir: Path, **kwargs) -> None:
        super().__init__(**kwargs)
        self._save_dir = Path(save_dir)
        self._save_dir.mkdir(parents=True, exist_ok=True)
        self._saved = 0

    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame, None]:
        self._saved += 1
        stem = self._save_dir / f"{datetime.now():%Y%m%d-%H%M%S}-{self._saved:03d}"
        with wave.open(str(stem.with_suffix(".wav")), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.segment_sample_rate)
            w.writeframes(audio)
        heard = []
        async for frame in super().run_stt(audio):
            if isinstance(frame, TranscriptionFrame):
                heard.append(frame.text.strip())
            yield frame
        stem.with_suffix(".txt").write_text(" ".join(heard), encoding="utf-8")


class RecordingLocalWhisperSTTService(SavesSegments, LocalWhisperSTTService):
    pass


class RecordingHedgedWhisperSTTService(SavesSegments, HedgedWhisperSTTService):
    pass
