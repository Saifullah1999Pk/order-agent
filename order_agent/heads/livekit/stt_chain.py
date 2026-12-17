"""Deepgram first, local Whisper second, as one LiveKit STT (spec 013, plan "Building it" and "Fallback").

RecogniserChain is LiveKit's stt.FallbackAdapter over [gateway STT, WhisperSTT]: the gateway (Deepgram through
LiveKit Cloud's inference gateway) streams, and Whisper is wrapped for streaming with the session's VAD, as LiveKit
requires. A failing or refusing gateway (an error, a timeout, the credit used up) moves the call to Whisper, and the
reason is logged; the adapter's own recovery check brings the gateway back when it answers again.

The chain carries the one ``caller_speech`` the agent and the hooks look for on ``session.stt`` (hold.py). Whisper
feeds it from inside, as on ``local``. A streaming recogniser cannot: ``heard`` is called for every event the agent's
stt_node passes on, and, while the gateway is the one answering, the first interim words start a recognition, a final
transcript ends it, and the final text is read for rupees (``as_rupees``). Whisper-only filters stay in WhisperSTT.

The gateway's audio seconds are summed from its STT metrics (a streaming STT reports RECOGNITION_USAGE; LiveKit 1.9.1
turns it into STTMetrics.audio_duration) for the end-of-call line (FR-005).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from livekit.agents import stt
from loguru import logger

from order_agent.heads.livekit.local_stt import WhisperSTT
from order_agent.heads.shared.hearing import as_rupees

GATEWAY_NAME = "deepgram"
WHISPER_NAME = "whisper"


@dataclass
class Heard:
    """One final transcript the agent heard: when (epoch seconds), which recogniser, and the text."""

    at: float
    recogniser: str
    text: str


class RecogniserChain(stt.FallbackAdapter):
    def __init__(self, gateway: stt.STT, whisper: WhisperSTT, *, vad: Any) -> None:
        # No retry of the same recogniser: a refusing gateway moves on to Whisper at once (a retry waits 5 s)
        super().__init__([gateway, whisper], vad=vad, max_retry_per_stt=0)
        self.gateway = gateway
        self.whisper = whisper
        self.caller_speech = whisper.caller_speech  # one object: Whisper feeds it itself, ``heard`` feeds it for Deepgram
        self.gateway_secs = 0.0
        self.transcripts: list[Heard] = []
        self._running = False  # a gateway recognition has started (interim words) and not ended (a final transcript)
        self._last_error = ""
        gateway.on("metrics_collected", self._on_gateway_metrics)
        gateway.on("error", self._on_gateway_error)
        self.on("stt_availability_changed", self._on_availability)

    # --- the gateway's side

    def _on_gateway_metrics(self, metrics: Any) -> None:
        self.gateway_secs += getattr(metrics, "audio_duration", 0.0) or 0.0

    def _on_gateway_error(self, error: Any) -> None:
        self._last_error = str(getattr(error, "error", error)) or type(error).__name__

    def _on_availability(self, ev: Any) -> None:
        name = GATEWAY_NAME if ev.stt is self.gateway else WHISPER_NAME
        if ev.available:
            logger.info(f"Speech recognition: {name} is available again")
        elif ev.stt is self.gateway:
            reason = self._last_error or "no reason given"
            logger.warning(f"Speech recognition moved from {GATEWAY_NAME} to local Whisper for this call: {reason}")
        else:
            logger.warning(f"Speech recognition: {name} failed ({self._last_error or 'no reason given'})")

    def usage_line(self) -> str:
        return f"Deepgram used {self.gateway_secs:.1f} s of audio (gateway)"

    # --- what the agent's stt_node passes on

    @property
    def recogniser(self) -> str:
        return GATEWAY_NAME if self._active_instance is self.gateway else WHISPER_NAME

    def heard(self, event: stt.SpeechEvent) -> stt.SpeechEvent:
        """Feeds CallerSpeech from a gateway event, reads its final text for rupees, and notes every final transcript."""
        gateway = self._active_instance is self.gateway
        if not gateway:
            self._recognition_over("")  # the gateway went away in the middle of one
        words = event.alternatives[0].text if event.alternatives else ""
        if event.type == stt.SpeechEventType.INTERIM_TRANSCRIPT:
            if gateway and words and not self._running:
                self._running = True
                self.caller_speech.recognition_started()
        elif event.type == stt.SpeechEventType.FINAL_TRANSCRIPT:
            if gateway:
                if event.alternatives:
                    words = event.alternatives[0].text = as_rupees(words)
                if not self._running:
                    self.caller_speech.recognition_started()
                self._running = False
                self.caller_speech.recognition_done(words)
                if words:
                    logger.debug(f"Transcription ({GATEWAY_NAME}): [{words}]")  # Whisper logs its own
            if words:
                self.transcripts.append(Heard(time.time(), self.recogniser, words))
        return event

    def stream_ended(self) -> None:
        """The agent's stream of events is over: nothing is being recognised any more."""
        self._recognition_over("")

    def _recognition_over(self, text: str) -> None:
        if self._running:
            self._running = False
            self.caller_speech.recognition_done(text)
