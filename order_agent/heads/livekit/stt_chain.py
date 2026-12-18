"""Deepgram first, local Whisper second, as one LiveKit STT (spec 013, plan "Building it" and "Fallback").

RecogniserChain is LiveKit's stt.FallbackAdapter over [gateway STT, WhisperSTT]: the gateway (Deepgram through
LiveKit Cloud's inference gateway) streams, and Whisper is wrapped for streaming with the session's VAD, as LiveKit
requires. A failing or refusing gateway (an error, a timeout, the credit used up) moves the call to Whisper, and the
reason is logged. LiveKit retries a brief drop once first. A running stream is never switched back: once the call has
moved to Whisper it stays there until it ends (LiveKit's recovery check only makes the gateway the first choice for
the next stream, i.e. the next call).

The chain carries the one ``caller_speech`` the agent and the hooks look for on ``session.stt`` (hold.py). Whisper
feeds it from inside, as on ``local``. A streaming recogniser cannot: ``heard`` is called for every event the agent's
stt_node passes on, and, while the gateway is the one answering, the first interim words start a recognition, a final
transcript ends it, and the final text is read for rupees (``as_rupees``). Whisper-only filters stay in WhisperSTT.

The gateway's audio seconds for the end-of-call line (FR-005) are the seconds of caller audio the agent passed on
while the chain existed (``audio_sent``), so the number can only be too high. The gateway's own figure
(RECOGNITION_USAGE, reported only when a final transcript arrives) is not used: it misses silent stretches and calls
without a transcript.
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
        # LiveKit's default retries: a brief drop retries the gateway after 0.1 s; a refusal (credit used up) is not
        # retryable and moves on to Whisper at once
        super().__init__([gateway, whisper], vad=vad)
        self.gateway = gateway
        self.whisper = whisper
        self.caller_speech = whisper.caller_speech  # one object: Whisper feeds it itself, ``heard`` feeds it for Deepgram
        self.gateway_secs = 0.0
        self.transcripts: list[Heard] = []
        self._running = False  # a gateway recognition has started (interim words) and not ended (a final transcript)
        self._moved = False  # the call has moved to Whisper and stays there
        self._last_error = ""
        self._whisper_error = ""
        gateway.on("error", self._on_gateway_error)
        self._stt_instances[1].on("error", self._on_whisper_error)  # the adapter around Whisper
        self.on("stt_availability_changed", self._on_availability)

    # --- the gateway's side

    def audio_sent(self, frame: Any) -> None:
        """A frame of the caller's audio went on to the recognisers (the agent's stt_node calls this for each). It counts
        while the gateway hears it: the call is on Deepgram, or a recovery stream to it is open (never after a refusal)."""
        if self._status[0].available or self._recovering():  # the gateway's own status: a new stream after a move is right
            self.gateway_secs += frame.duration

    def _recovering(self) -> bool:
        task = self._status[0].recovering_stream_task  # private to LiveKit 1.9.1 (pinned), like _active_instance
        return task is not None and not task.done()

    @staticmethod
    def _reason(error: Any) -> str:
        inner = getattr(error, "error", error)
        return str(inner) or type(inner).__name__

    def _on_gateway_error(self, error: Any) -> None:
        self._last_error = self._reason(error)
        self._recognition_over("")  # a retry opens a new connection: the words heard on the old one die with it

    def _on_whisper_error(self, error: Any) -> None:
        self._whisper_error = self._reason(error)

    def _on_availability(self, ev: Any) -> None:
        if ev.stt is self.gateway:
            if ev.available:  # LiveKit does not switch a running stream back: this is for the next call
                logger.info(f"Speech recognition: {GATEWAY_NAME} answers again; this call stays on Whisper")
            else:
                self._moved = True
                self._recognition_over("")  # words that were coming from the gateway never will
                reason = self._last_error or "no reason given"
                logger.warning(f"Speech recognition moved from {GATEWAY_NAME} to local Whisper for this call: {reason}")
        elif not ev.available:
            logger.warning(f"Speech recognition: {WHISPER_NAME} failed ({self._whisper_error or 'no reason given'})")

    def usage_line(self) -> str:
        return f"Deepgram used {self.gateway_secs:.1f} s of audio (gateway)"

    # --- what the agent's stt_node passes on

    @property
    def recogniser(self) -> str:
        # _active_instance is private to LiveKit 1.9.1 (pinned): it is set before a stream's first event is sent
        return GATEWAY_NAME if self._active_instance is self.gateway and not self._moved else WHISPER_NAME

    def heard(self, event: stt.SpeechEvent) -> stt.SpeechEvent:
        """Feeds CallerSpeech from a gateway event, reads its final text for rupees, and notes every final transcript."""
        gateway = self.recogniser == GATEWAY_NAME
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
        """The agent's stream of events is over: nothing is being recognised any more. A stream that starts next starts
        on whichever recogniser is available then, so the move to Whisper is forgotten."""
        self._recognition_over("")
        self._moved = False

    def _recognition_over(self, text: str) -> None:
        if self._running:
            self._running = False
            self.caller_speech.recognition_done(text)
