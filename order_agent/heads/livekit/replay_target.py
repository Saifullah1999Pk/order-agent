"""The agent as voiceregress replays it: ``target: order_agent.heads.livekit.replay_target:build``, and its recogniser
for audio tests: ``recogniser: order_agent.heads.livekit.replay_target:build_stt``.

A replay looks at one decision of the model, so this is the job's real prompt, tools and first model, without the
speech, the second (hedging) model or the order rules behind the tools. The tools only exist to be described: calling
one is an error.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from google.genai import types as genai_types
from livekit.agents import Agent, function_tool
from livekit.agents.llm import RawFunctionTool
from livekit.plugins import google

from order_agent.config import load_settings, require_google_key
from order_agent.controller.toolspecs import ToolSpec
from order_agent.heads.livekit.local_stt import load_whisper_model, whisper_for_job
from order_agent.heads.livekit.session_factory import check_stt, gateway_stt, genai_http_options
from order_agent.heads.livekit.tools import raw_schema
from order_agent.jobs.registry import JobRegistry

RESTAURANTS = Path(__file__).resolve().parents[3] / "restaurants"


def _described(spec: ToolSpec) -> RawFunctionTool:
    async def never(raw_arguments: dict[str, object]) -> str:
        raise RuntimeError(f"{spec.name} was called in a replay")

    return function_tool(never, raw_schema=raw_schema(spec))


def _job(agent_inputs: dict[str, Any], started_at: datetime) -> Any:
    registry = JobRegistry(RESTAURANTS)
    now = started_at.astimezone(ZoneInfo("Asia/Karachi")).replace(tzinfo=None)  # jobs use the page's local time
    return registry.create(registry.parse_request(agent_inputs), now)


def build(agent_inputs: dict[str, Any], started_at: datetime) -> Agent:
    """``agent_inputs``: a call request {"job_id", "choice_id", "fields"}, as the call page sends it."""
    job = _job(agent_inputs, started_at)
    settings = load_settings()
    model = google.LLM(model=settings.model, api_key=require_google_key(settings),
                       http_options=genai_types.HttpOptions(**genai_http_options()))
    return Agent(instructions=job.instructions(), tools=[_described(spec) for spec in job.tool_specs()], llm=model)


def build_stt(agent_inputs: dict[str, Any], started_at: datetime) -> Any:
    """The call's recogniser as session_factory builds it for this job, without the Whisper fallback: in a test, a
    gateway failure must show as an error, not as Whisper's words."""
    job = _job(agent_inputs, started_at)
    settings = load_settings()
    check_stt(settings)
    if settings.stt == "deepgram":
        return gateway_stt(settings, job.stt_hint(), job.key_terms())
    return whisper_for_job(job, load_whisper_model(settings.whisper_model))
