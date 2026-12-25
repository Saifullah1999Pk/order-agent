"""One call on a live LiveKit room: the AgentSession and everything wired to it (spec 011; shared with the phone calls
of spec 012, phone/live.py), and the browser call's start."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from loguru import logger

from order_agent.config import Settings
from order_agent.controller.session import CallSession
from order_agent.heads.livekit.session_factory import SpeechModels, load_speech_models

MODELS_KEY = "speech_models"
CALLER_JOIN_SECS = 60.0  # the join pass is valid for 60 s; a caller who has not joined by then never will


@dataclass
class LiveParts:
    """What takes time to get ready, so a phone call has it before anybody picks up."""

    models: SpeechModels
    model: str  # the Gemini model that answered the probe


@dataclass
class LiveSession:
    session: Any
    agent: Any
    bridge: Any
    hooks: Any


async def prepare(ctx: Any, settings: Settings) -> LiveParts:
    from order_agent.heads.livekit.session_factory import choose_model

    models = ctx.proc.userdata.get(MODELS_KEY)
    if models is None:
        models = ctx.proc.userdata[MODELS_KEY] = load_speech_models(settings)
    model = await choose_model(settings)
    logger.info(f"Using gemini model {model}")
    return LiveParts(models, model)


def wire(ctx: Any, call: CallSession, settings: Settings, parts: LiveParts,
         *, delete_room: Callable[[], Awaitable[object]] | None = None,
         machine: Callable[[], bool] | None = None, away: Callable[[], bool] | None = None,
         opening_sound: Any = None) -> LiveSession:
    """The AgentSession from settings, the job's agent, the event bridge, latency lines, the result card and the hooks;
    the room is connected, the session not started. ``machine``: whether the far end is no person, ``away``: whether the agent is out of
    the conversation (both JobAgent);
    ``opening_sound``: the job's opening line as sound, made beforehand (LiveKitHooks)."""
    from order_agent.heads.livekit.agent import build_agent
    from order_agent.heads.livekit.bridge import SessionBridge
    from order_agent.heads.livekit.hooks import LiveKitHooks, ResultSender
    from order_agent.heads.livekit.latency import LatencyLogger
    from order_agent.heads.livekit.session_factory import build_llm, build_session
    from order_agent.heads.livekit.stt_chain import RecogniserChain

    session = build_session(settings, call.job, models=parts.models, llm=build_llm(settings, parts.model))
    agent = build_agent(call, settings, machine, away)
    hooks = LiveKitHooks(session, agent, send_result=ResultSender(ctx.room.local_participant, call).send,
                         delete_room=delete_room or (lambda: ctx.delete_room()), opening_sound=opening_sound)
    bridge = SessionBridge(call, hangup=hooks.hangup)
    bridge.away = away or bridge.away
    bridge.attach(session)
    LatencyLogger(llm_stage=agent.llm_stage_secs).attach(session)
    if isinstance(session.stt, RecogniserChain):  # the gateway's minutes (spec 013 FR-005)
        session.on("close", lambda _ev: logger.info(session.stt.usage_line()))
    session.on("close", lambda _ev: agent.stop_recording())
    session.on("close", lambda _ev: ctx.shutdown(reason="agent session closed"))  # the job ends with the session
    call.attach_hooks(hooks)
    return LiveSession(session, agent, bridge, hooks)


async def start_live_session(ctx: Any, call: CallSession, settings: Settings) -> None:
    """A browser call: the session starts, then waits for the caller and opens the call."""
    from order_agent.heads.livekit.session_factory import room_options

    parts = await prepare(ctx, settings)
    await ctx.connect()
    live = wire(ctx, call, settings, parts)
    await live.session.start(live.agent, room=ctx.room, room_options=room_options())
    from order_agent.heads.livekit.call_recorder import start_recording

    await start_recording(ctx, live, call, settings)
    try:
        await asyncio.wait_for(ctx.wait_for_participant(), CALLER_JOIN_SECS)
    except asyncio.TimeoutError:
        logger.warning("The caller never joined; ending the call")
        ctx.shutdown(reason="caller never joined")
        return
    live.bridge.channel_up()
