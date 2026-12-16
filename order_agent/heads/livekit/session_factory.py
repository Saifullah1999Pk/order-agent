"""The call's AgentSession, built from Settings (spec 011, research R2, R6, R12; FR-006).

Speech is local (Whisper STT and Kokoro TTS spoken clause by clause); the LLM is Gemini through LiveKit's Google
plugin, with the model the probe picks (primary, else the fallback, as on the Pipecat head) and the same HTTP retry
options. End of turn is LiveKit's local v1-mini turn detector (pinned: free, on CPU) over Silero VAD segments, or VAD
alone with ORDER_AGENT_TURN=vad (open item O3's fallback); endpointing keeps LiveKit's defaults (0.3/2.5 s with the
audio turn detector, 0.5/3.0 s with VAD alone). Interruptions use VAD with false-interruption resume;
preemptive LLM generation is on (both free and local). LiveKit's caller-away timer is off: our own opening timer and
empty-reply nudges drive silence (R4). Up to 10 tool steps per turn (LiveKit's default of 3 would cut a plan plus
several add rounds; Pipecat has no cap). Neither LiveKit nor google-genai retries the LLM: when the first model is slow
or fails, the other one (its own free quota) is asked as well and the first answer is used (hedged_llm.py), so only both
models failing ends the call with the bridge's unavailable line.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from google.genai import types as genai_types
from livekit.agents import APIConnectOptions, AgentSession, SessionConnectOptions, inference
from livekit.agents.voice import room_io
from livekit.agents.voice.turn import TurnHandlingOptions
from livekit.plugins import google, silero
from loguru import logger

from order_agent.config import Settings, pick_model, require_google_key
from order_agent.controller.job import Job
from order_agent.heads.livekit.hedged_llm import HedgedLLM
from order_agent.heads.livekit.local_stt import load_whisper_model, whisper_for_job
from order_agent.heads.livekit.local_tts import KokoroTTS, clause_tts, load_kokoro
from order_agent.heads.shared.gemini_probe import llm_http_options, make_probe

MAX_TOOL_STEPS = 10
LLM_HEDGE_SECS = 2.5  # no reply yet: ask the other model as well (usual first words: 1 to 2 s)
LLM_TIMEOUT_SECS = 12.0  # per model; the slowest reply seen on 2026-12-14 took over 6 s
GENAI_ATTEMPTS = 1
LLM_CONN_OPTIONS = APIConnectOptions(max_retry=0, timeout=LLM_TIMEOUT_SECS)


def genai_http_options() -> dict:
    """The shared google-genai options without its own retries: the other model is the retry (LiveKit head only)."""
    options = llm_http_options()
    options["retry_options"] = {**options["retry_options"], "attempts": GENAI_ATTEMPTS}
    return options


@dataclass
class SpeechModels:
    """The local models one agent process loads once and every call shares."""

    whisper: Any
    kokoro: Any
    vad: Any


def load_speech_models(settings: Settings) -> SpeechModels:
    """Whisper (settings.whisper_model), Kokoro and Silero VAD; the agent server calls this once per process."""
    return SpeechModels(whisper=load_whisper_model(settings.whisper_model), kokoro=load_kokoro(), vad=silero.VAD.load())


def turn_handling(settings: Settings) -> TurnHandlingOptions:
    detection = inference.TurnDetector(version="v1-mini") if settings.turn == "v1-mini" else "vad"
    return TurnHandlingOptions(
        turn_detection=detection,
        interruption={"mode": "vad", "resume_false_interruption": True},
        preemptive_generation={"enabled": True, "preemptive_tts": False},
    )


async def choose_model(settings: Settings, probe: Callable[[str], Awaitable[bool]] | None = None) -> str:
    """The Gemini model for this call: the primary if a 1-token probe succeeds, else the fallback."""
    return await pick_model(settings, probe or make_probe(settings))


def build_llm(settings: Settings, model: str) -> HedgedLLM:
    """Gemini with ``model`` first; the other of the primary and fallback models joins in when it is slow or fails."""
    names = dict.fromkeys((model, settings.model, settings.fallback_model))
    models = [google.LLM(model=name, api_key=require_google_key(settings),
                         http_options=genai_types.HttpOptions(**genai_http_options())) for name in names]
    # Gemini refuses to go on after a tool call without its signature, and the plugin keeps them per model: one shared
    # store lets either model go on after the other's call (phone call 20261216-174201).
    try:
        for other in models[1:]:
            other._thought_signatures = models[0]._thought_signatures
    except AttributeError:  # private to the plugin: a later version may keep them elsewhere
        logger.warning("The Gemini plugin has no _thought_signatures; a model may refuse to go on after the other's tool call")
    return HedgedLLM(models, hedge_secs=LLM_HEDGE_SECS, limit_secs=LLM_TIMEOUT_SECS)


def llm_session_options() -> dict:
    """The AgentSession options every call shares, live or in text mode: the tool-step cap, no caller-away timer,
    and the LLM connection options (no LiveKit retries, 12 s per model)."""
    return {
        "max_tool_steps": MAX_TOOL_STEPS,
        "user_away_timeout": None,
        "conn_options": SessionConnectOptions(llm_conn_options=LLM_CONN_OPTIONS),
    }


def build_session(settings: Settings, job: Job, *, models: SpeechModels, llm: Any) -> AgentSession:
    return AgentSession(
        stt=whisper_for_job(job, models.whisper),
        vad=models.vad,
        llm=llm,
        tts=clause_tts(KokoroTTS(kokoro=models.kokoro)),
        turn_handling=turn_handling(settings),
        **llm_session_options(),
    )


def room_options() -> room_io.RoomOptions:
    """The session ends when the caller leaves the room."""
    return room_io.RoomOptions(close_on_disconnect=True)
