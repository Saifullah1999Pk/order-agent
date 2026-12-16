"""The LiveKit agent server: one AgentServer with one entrypoint, explicit dispatch only (spec 011, research R1/R9,
contracts/agent-callbacks.md, FR-013).

The web app creates each call's room and a dispatch to the agent's name (settings.livekit_name) whose metadata is the call request
({"call_id", "job_id", "choice_id", "fields"}); a SIP dispatch rule could set the same metadata. For each job request
the server asks the web app first (call-start): only the call that holds the one-call slot is accepted. The
entrypoint builds the job from the metadata and starts the call; however the call ends (normal end, the caller left,
an error, the agent shutting down) the job's shutdown callback writes a call_dropped report if none exists and
tells the web app (call-end), so the slot is freed.

Each process loads Whisper, Kokoro, Silero VAD and the turn detector once (setup_fnc), and only one idle process is
kept (LiveKit's default would load the speech models once per CPU).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from loguru import logger

from order_agent.config import Settings, load_settings
from order_agent.controller.session import CallSession
from order_agent.heads.livekit.callbacks import WebAppCallbacks
from order_agent.heads.livekit.session_factory import load_speech_models
from order_agent.heads.shared.call_request import karachi_now
from order_agent.jobs.registry import CallRequest, JobRegistry

MODELS_KEY = "speech_models"
CALLER_JOIN_SECS = 60.0  # the join pass is valid for 60 s; a caller who has not joined by then never will


def read_dispatch(metadata: str, registry: JobRegistry) -> tuple[str, CallRequest]:
    """The call id and the validated call request in a dispatch's metadata; ValueError when either is missing or
    invalid. The deliver-by time is not re-checked against the clock: the web app did that when it issued the pass,
    and a time that was fine a second ago must not refuse the call now."""
    try:
        data = json.loads(metadata) if metadata else None
    except ValueError:
        raise ValueError("the dispatch metadata is not JSON") from None
    if not isinstance(data, dict):
        raise ValueError("the dispatch metadata is not a call request")
    call_id = data.get("call_id")
    if not isinstance(call_id, str) or not call_id:
        raise ValueError("the dispatch metadata has no call_id")
    return call_id, registry.parse_request(data, None)


def preload_turn_detector() -> None:
    """The local v1-mini end-of-turn model's weights, once per process."""
    import livekit.local_inference as local_inference

    local_inference.init_eot()


async def start_live_session(ctx: Any, call: CallSession, settings: Settings) -> None:
    """Wires one call onto LiveKit: the AgentSession from settings, the job's agent, the event bridge, latency lines,
    the result card and the hooks; then waits for the caller and opens the call."""
    from order_agent.heads.livekit.agent import build_agent
    from order_agent.heads.livekit.bridge import SessionBridge
    from order_agent.heads.livekit.hooks import LiveKitHooks, ResultSender
    from order_agent.heads.livekit.latency import LatencyLogger
    from order_agent.heads.livekit.session_factory import build_llm, build_session, choose_model, room_options

    models = ctx.proc.userdata.get(MODELS_KEY)
    if models is None:
        models = ctx.proc.userdata[MODELS_KEY] = load_speech_models(settings)
    model = await choose_model(settings)
    logger.info(f"Using gemini model {model}")
    session = build_session(settings, call.job, models=models, llm=build_llm(settings, model))
    agent = build_agent(call, settings)
    hooks: list[LiveKitHooks] = []

    async def hang_up() -> None:
        if hooks:
            await hooks[0].hangup()

    bridge = SessionBridge(call, hangup=hang_up)
    bridge.attach(session)
    LatencyLogger(llm_stage=agent.llm_stage_secs).attach(session)
    session.on("close", lambda _ev: ctx.shutdown(reason="agent session closed"))  # the job ends with the session

    await ctx.connect()
    result = ResultSender(ctx.room.local_participant, call)
    hooks.append(LiveKitHooks(session, agent, send_result=result.send, delete_room=lambda: ctx.delete_room()))
    call.attach_hooks(hooks[0])
    await session.start(agent, room=ctx.room, room_options=room_options())
    try:
        await asyncio.wait_for(ctx.wait_for_participant(), CALLER_JOIN_SECS)
    except asyncio.TimeoutError:
        logger.warning("The caller never joined; ending the call")
        ctx.shutdown(reason="caller never joined")
        return
    bridge.channel_up()


class CallServer:
    """The agent server's three hooks, with what they need injected (tests pass fakes)."""

    def __init__(
        self,
        settings: Settings,
        *,
        registry: JobRegistry | None = None,
        callbacks: Any = None,
        start_session: Callable[[Any, CallSession, Settings], Awaitable[None]] = start_live_session,
        clock: Callable[[], datetime] = karachi_now,
    ) -> None:
        self.settings = settings
        self.registry = registry or JobRegistry()
        self.callbacks = callbacks or WebAppCallbacks.from_settings(settings)
        self._start_session = start_session
        self._clock = clock

    async def on_request(self, req: Any) -> None:
        """Accept the job only when the metadata is a valid call request and the web app says it is the current
        call (call-start 200); otherwise reject it, so no call starts. Once call-start was answered with anything
        but a clear 409 (another call), the app may hold the slot for this call: if the job is then not run (the
        accept fails, or it is rejected) call-end is posted at once, so the slot is not held until the app's safety
        net frees it."""
        try:
            call_id, request = read_dispatch(req.job.metadata, self.registry)
        except ValueError as exc:
            logger.warning(f"Job request rejected: {exc}")
            await req.reject()
            return
        room = req.room.name
        status = await self.callbacks.call_start_status(call_id, room, request.job_id)
        if status == 200:
            try:
                await req.accept(name="Agent")
            except Exception:
                logger.exception("The job could not be accepted; freeing the call's slot")
                await self._free(call_id, room)
            return
        try:
            await req.reject()
        except Exception:
            logger.exception("The job could not be rejected")
        if status != 409:
            await self._free(call_id, room)

    async def _free(self, call_id: str, room: str) -> None:
        try:
            await self.callbacks.call_end(call_id, room, "no_report", "")
        except Exception:
            logger.exception("Could not post call-end")

    async def entrypoint(self, ctx: Any) -> None:
        room = ctx.room.name
        try:
            call_id, request = read_dispatch(ctx.job.metadata, self.registry)
        except ValueError as exc:
            logger.error(f"Call not started: {exc}")
            ctx.shutdown(reason="bad call request")
            return
        calls: list[CallSession] = []

        async def ended() -> None:
            await self._ended(calls[0] if calls else None, call_id, room)

        ctx.add_shutdown_callback(ended)  # before the job is built: however the job ends, call-end is posted
        try:
            job = self.registry.create(request, self._clock(), None)
            call = CallSession(job, reports_dir=self.settings.reports_dir, now=self._clock())
        except Exception:
            logger.exception("Call not started: the job could not be built")
            ctx.shutdown(reason="bad call request")
            return
        calls.append(call)
        logger.info(f"LiveKit call {call_id} starting ({request.job_id})")
        try:
            await self._start_session(ctx, call, self.settings)
        except Exception:
            logger.exception("The call could not be started")
            ctx.shutdown(reason="call setup failed")

    async def _ended(self, call: CallSession | None, call_id: str, room: str) -> None:
        if call is None:  # the job was never built
            await self.callbacks.call_end(call_id, room, "no_report", "")
            return
        try:
            await call.drop()  # a call_dropped report unless the call already wrote one
        except Exception:
            logger.exception("Could not write the call_dropped report")
        report = call.report
        outcome = getattr(report, "outcome", None) or "no_report"
        name = call.report_path.name if call.report_path is not None else ""
        await self.callbacks.call_end(call_id, room, outcome, name)


# --- module-level hooks for the AgentServer (a job process finds them by import)

_SERVER: CallServer | None = None


def _call_server() -> CallServer:
    global _SERVER
    if _SERVER is None:
        _SERVER = CallServer(load_settings())
    return _SERVER


def prewarm(proc: Any) -> None:
    settings = load_settings()
    proc.userdata[MODELS_KEY] = load_speech_models(settings)  # Whisper, Kokoro, Silero VAD
    if settings.turn == "v1-mini":
        preload_turn_detector()


async def on_request(req: Any) -> None:
    await _call_server().on_request(req)


async def entrypoint(ctx: Any) -> None:
    await _call_server().entrypoint(ctx)


def build_server(settings: Settings) -> Any:
    from livekit.agents import AgentServer

    agent_server = AgentServer(
        ws_url=settings.livekit_url,
        api_key=settings.livekit_api_key,
        api_secret=settings.livekit_api_secret,
        num_idle_processes=1,
        setup_fnc=prewarm,
    )
    agent_server.rtc_session(entrypoint, agent_name=settings.livekit_name, on_request=on_request)
    return agent_server


def run() -> None:
    """`python -m order_agent.heads.livekit dev|start|download-files` (LiveKit's CLI)."""
    from livekit.agents import cli

    cli.run_app(build_server(load_settings()))
