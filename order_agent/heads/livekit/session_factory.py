"""The call's AgentSession, built from Settings (spec 011, research R2, R6, R12; FR-006).

Speech is local (Whisper STT, or with ORDER_AGENT_STT=deepgram Deepgram through LiveKit's gateway with Whisper as the
fallback, stt_chain.py; and Kokoro TTS spoken clause by clause); the LLM is Gemini through LiveKit's Google
plugin, with the model the probe picks (primary, else the fallback, as on the Pipecat head) and the same HTTP retry
options. End of turn is LiveKit's local v1-mini turn detector (pinned: free, on CPU) over Silero VAD segments, or VAD
alone with ORDER_AGENT_TURN=vad (open item O3's fallback); endpointing keeps LiveKit's defaults (0.3/2.5 s with the
audio turn detector, 0.5/3.0 s with VAD alone). Interruptions use VAD with false-interruption resume;
preemptive LLM generation is off since 2026-12-25: a reply started before the caller has finished is thrown away when
they go on, and on call 9c36b5a4 those requests used up Gemini's free per-minute quota. LiveKit's caller-away timer is off: our own opening timer and
empty-reply nudges drive silence (R4). Up to 10 tool steps per turn (LiveKit's default of 3 would cut a plan plus
several add rounds; Pipecat has no cap). Neither LiveKit nor google-genai retries the LLM: when the first model is slow
or fails, the other one (its own free quota) is asked as well and the first answer is used (hedged_llm.py), so only both
models failing ends the call with the bridge's unavailable line; a model out of quota is waited for up to
LLM_REFUSED_SECS, and the caller hears LLM_WAIT_LINE meanwhile.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

from google.genai import types as genai_types
from livekit.agents import APIConnectOptions, AgentSession, SessionConnectOptions, inference
from livekit.agents.types import NOT_GIVEN
from livekit.agents.voice import room_io
from livekit.agents.voice.turn import TurnHandlingOptions
from livekit.plugins import google, silero
from loguru import logger

from order_agent.config import Settings, pick_model, require_google_key
from order_agent.controller.job import Job
from order_agent.heads.livekit.hedged_llm import HedgedLLM
from order_agent.heads.livekit.local_stt import load_whisper_model, whisper_for_job
from order_agent.heads.livekit.local_tts import KokoroTTS, clause_tts, load_kokoro
from order_agent.heads.livekit.stt_chain import RecogniserChain
from order_agent.heads.shared.hearing import hint_terms
from order_agent.heads.shared.gemini_probe import llm_http_options, make_probe

MAX_TOOL_STEPS = 10
LLM_HEDGE_SECS = 2.5  # no reply yet: ask the other model as well (usual first words: 1 to 2 s)
LLM_TIMEOUT_SECS = 12.0  # per model; the slowest reply seen on 2026-12-14 took over 6 s
LLM_REFUSED_SECS = 30.0  # models that refused for now (quota, high demand) are waited for this long (call 9c36b5a4)
LLM_WAIT_LINE = "One moment, please. "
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
        preemptive_generation={"enabled": False},
    )


async def choose_model(settings: Settings, probe: Callable[[str], Awaitable[bool]] | None = None) -> str:
    """The Gemini model for this call: the primary if a 1-token probe succeeds, else the fallback."""
    return await pick_model(settings, probe or make_probe(settings))


def build_llm(settings: Settings, model: str) -> HedgedLLM:
    """Gemini with ``model`` first; the other of the primary and fallback models joins in when it is slow or fails,
    then the third (settings.third_model)."""
    names = dict.fromkeys(name for name in (model, settings.model, settings.fallback_model, settings.third_model) if name)
    models = [google.LLM(model=name, api_key=require_google_key(settings),
                         http_options=genai_types.HttpOptions(**genai_http_options())) for name in names]
    # Gemini refuses to go on after a tool call without its signature, and the plugin keeps them per model: one shared
    # store lets either model go on after the other's call (phone call 20261216-174201).
    try:
        for other in models[1:]:
            other._thought_signatures = models[0]._thought_signatures
    except AttributeError:  # private to the plugin: a later version may keep them elsewhere
        logger.warning("The Gemini plugin has no _thought_signatures; a model may refuse to go on after the other's tool call")
    return HedgedLLM(models, hedge_secs=LLM_HEDGE_SECS, limit_secs=LLM_TIMEOUT_SECS,
                     refused_secs=LLM_REFUSED_SECS, wait_line=LLM_WAIT_LINE)


def llm_session_options() -> dict:
    """The AgentSession options every call shares, live or in text mode: the tool-step cap, no caller-away timer,
    and the LLM connection options (no LiveKit retries, 12 s per model)."""
    return {
        "max_tool_steps": MAX_TOOL_STEPS,
        "user_away_timeout": None,
        "conn_options": SessionConnectOptions(llm_conn_options=LLM_CONN_OPTIONS),
    }


def check_stt(settings: Settings) -> None:
    """Refuses a speech setting the LiveKit head cannot use, in plain words (at start-up, and again for each call)."""
    if settings.stt == "groq":
        raise ValueError("ORDER_AGENT_STT=groq is for the Pipecat voice agent only; on LiveKit use 'local' or 'deepgram'")


def recogniser_line(settings: Settings) -> str:
    """The start-up line saying which recogniser calls use, and so whether they spend the gateway's free credit."""
    if settings.stt == "deepgram":
        return "Speech recognition: Deepgram through LiveKit's gateway (uses its free credit), local Whisper as fallback"
    return "Speech recognition: local Whisper"


def gateway_stt(settings: Settings, hint: str | None, extra: Iterable[str] = ()) -> inference.STT:
    """Deepgram through LiveKit Cloud's gateway as the call uses it: the model from settings, English, smart formatting,
    numbers as digits, and as key terms the dish names of the job's hint, then the job's ``extra`` terms (compare_stt.py
    builds the same one)."""
    options: dict[str, Any] = {"smart_format": True, "numerals": True}
    if terms := hint_terms(hint, extra):
        options["keyterm"] = terms
    return inference.STT(
        settings.deepgram_model, language="en", extra_kwargs=options,
        api_key=settings.livekit_api_key or NOT_GIVEN, api_secret=settings.livekit_api_secret or NOT_GIVEN)


def build_stt(settings: Settings, job: Job, models: SpeechModels) -> Any:
    """The call's recogniser (spec 013). ``local``: Whisper alone, as before. ``deepgram``: Deepgram Nova-3 through
    LiveKit Cloud's gateway, English, with the job's dish names as key terms, smart formatting and numbers as digits;
    Whisper (streamed by the session's VAD) takes over for the call if the gateway fails or refuses."""
    check_stt(settings)
    whisper = whisper_for_job(job, models.whisper)
    if settings.stt != "deepgram":
        return whisper
    gateway = gateway_stt(settings, job.stt_hint(), job.key_terms())
    return RecogniserChain(gateway, whisper, vad=models.vad)


def build_session(settings: Settings, job: Job, *, models: SpeechModels, llm: Any) -> AgentSession:
    return AgentSession(
        stt=build_stt(settings, job, models),
        vad=models.vad,
        llm=llm,
        tts=clause_tts(KokoroTTS(kokoro=models.kokoro)),
        turn_handling=turn_handling(settings),
        **llm_session_options(),
    )


def room_options() -> room_io.RoomOptions:
    """The session ends when the caller leaves the room. Typed chat is not caller speech: a talk-to-order page may send
    data (its cart's answer, spec 015), and nothing it types may count as heard."""
    return room_io.RoomOptions(close_on_disconnect=True, text_input=False)
