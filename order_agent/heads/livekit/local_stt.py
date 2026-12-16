"""Local Whisper as a LiveKit STT (spec 011, research R11).

faster-whisper (``small``, int8, CPU, as the Pipecat head) transcribes each speech segment the session's VAD cuts:
the STT is not streaming, so LiveKit wraps it in its stt.StreamAdapter with the session's Silero VAD by itself. The
job's Whisper hint is the prompt. Segments that are probably speech, or whose words score well, are kept, and every
other one is logged; then a transcript that is only the hint coming back, or only a Whisper silence phantom, is
dropped (heads/shared/hearing.py) so the agent never hears words nobody said. An empty
transcript is not passed on by LiveKit.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import numpy as np
from livekit import rtc
from livekit.agents import stt, utils
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN, APIConnectOptions, NotGivenOr
from loguru import logger

from order_agent.controller.job import Job
from order_agent.heads.livekit.hold import CallerSpeech
from order_agent.heads.shared.hearing import NO_SPEECH_PROB, as_rupees, confident_speech, echoes_hint, is_whisper_phantom

WHISPER_RATE = 16000
LANGUAGE = "en"

_MODELS: dict[tuple[str, str, str], Any] = {}


def load_whisper_model(name: str, *, device: str = "cpu", compute_type: str = "int8",
                       factory: Callable[..., Any] | None = None) -> Any:
    """The faster-whisper model, loaded once per process (the agent server preloads it before the first call)."""
    key = (name, device, compute_type)
    if key not in _MODELS:
        if factory is None:
            from faster_whisper import WhisperModel  # heavy: imported only when a model is first loaded

            factory = WhisperModel
        _MODELS[key] = factory(name, device=device, compute_type=compute_type)
    return _MODELS[key]


def _mono_16k(buffer: utils.AudioBuffer) -> np.ndarray:
    """The segment as float32 samples in [-1, 1], mono, 16 kHz (what Whisper reads)."""
    frame = rtc.combine_audio_frames(buffer) if isinstance(buffer, list) else buffer
    if frame.num_channels > 1:  # Whisper reads one channel; mixing is enough for a phone line
        mixed = np.frombuffer(frame.data, dtype=np.int16).reshape(-1, frame.num_channels).mean(axis=1)
        data = mixed.astype(np.int16).tobytes()
        frame = rtc.AudioFrame(data=data, sample_rate=frame.sample_rate, num_channels=1,
                               samples_per_channel=frame.samples_per_channel)
    if frame.sample_rate != WHISPER_RATE:
        resampler = rtc.AudioResampler(frame.sample_rate, WHISPER_RATE, num_channels=1)
        frames = resampler.push(frame) + resampler.flush()
        frame = rtc.combine_audio_frames(frames)
    return np.frombuffer(frame.data, dtype=np.int16).astype(np.float32) / 32768.0


class WhisperSTT(stt.STT):
    def __init__(self, *, model: Any, hint: str | None = None, menu: bool = True,
                 no_speech_prob: float = NO_SPEECH_PROB) -> None:
        super().__init__(capabilities=stt.STTCapabilities(streaming=False, interim_results=False))
        self._model = model
        self._hint = hint
        self._menu = menu  # the stricter echo test for a menu hint (every LiveKit restaurant call is in menu mode)
        # TODO(spec 011 Stage 2): the job should declare whether its hint is a menu (the help line's may not be);
        # whisper_for_job then passes that instead of this default.
        self._no_speech_prob = no_speech_prob
        self.caller_speech = CallerSpeech()  # the agent holds a reply while a recognition is running (hold.py)

    @property
    def model(self) -> str:
        return "faster-whisper"

    @property
    def provider(self) -> str:
        return "local"

    async def _recognize_impl(
        self,
        buffer: utils.AudioBuffer,
        *,
        language: NotGivenOr[str] = NOT_GIVEN,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> stt.SpeechEvent:
        text = ""
        self.caller_speech.recognition_started()
        try:
            text = await self._heard(_mono_16k(buffer))
        finally:
            self.caller_speech.recognition_done(text)
        return stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            request_id=utils.shortuuid(),
            alternatives=[stt.SpeechData(language=LANGUAGE, text=text)],
        )

    async def _heard(self, samples: np.ndarray) -> str:
        """What the caller said in this segment; "" for none."""
        model, hint = self._model, self._hint

        def transcribe() -> list:
            # transcribe() is lazy: consume the segments here, in the worker thread, not on the event loop
            segments, _ = model.transcribe(samples, language=LANGUAGE, initial_prompt=hint)
            return list(segments)

        segments = await asyncio.to_thread(transcribe)
        if not segments:
            logger.warning(f"Whisper found no words in {len(samples) / WHISPER_RATE:.1f} s of audio")
        text = confident_speech(segments, self._no_speech_prob)
        if text and hint and echoes_hint(text, hint, self._menu):
            logger.warning(f"Dropped a transcript that only echoes the prompt: {text!r}")
            text = ""
        if text and is_whisper_phantom(text):
            logger.warning(f"Dropped a transcript that is only a Whisper silence phantom: {text!r}")
            text = ""
        text = as_rupees(text)  # "$6.50" is 650 rupees: the LLM, the rules and the report all read this line
        if text:
            logger.debug(f"Transcription (local): [{text}]")
        return text


def whisper_for_job(job: Job, model: Any) -> WhisperSTT:
    """Local Whisper prompted with the job's hint."""
    return WhisperSTT(model=model, hint=job.stt_hint())
