"""The agent on the Pipecat head as voiceregress replays it: ``driver: pipecat``,
``target: order_agent.heads.voice.replay_target:build`` and, for audio tests,
``recogniser: order_agent.heads.voice.replay_target:build_stt``.

As on LiveKit (heads/livekit/replay_target.py), a replay looks at one decision of the model: the job's real prompt,
tools and Gemini model, without speech, the backup model or the order rules behind the tools. The tools have no
handler, so nothing can run them. voiceregress is not a dependency: install it beside order-agent to replay.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.services.google.llm import GoogleLLMService

from order_agent.config import load_settings, require_google_key
from order_agent.heads.shared.call_request import brief_for_call
from order_agent.heads.shared.gemini_probe import llm_http_options
from order_agent.heads.voice.fast_stt import build_stt as head_stt
from order_agent.jobs.registry import JobRegistry

RESTAURANTS = Path(__file__).resolve().parents[3] / "restaurants"


def _replay_agent(llm: Any, context: Any) -> Any:
    from voiceregress.adapters.pipecat.transcript import ReplayAgent

    return ReplayAgent(llm=llm, context=context)


def build(agent_inputs: dict[str, Any], started_at: datetime) -> Any:
    """``agent_inputs``: a call request {"job_id", "choice_id", "fields"}, as the call page sends it."""
    registry = JobRegistry(RESTAURANTS)
    now = started_at.astimezone(ZoneInfo("Asia/Karachi")).replace(tzinfo=None)  # jobs use the page's local time
    job = registry.create(registry.parse_request(agent_inputs), now)
    settings = load_settings()
    llm = GoogleLLMService(
        api_key=require_google_key(settings),
        settings=GoogleLLMService.Settings(model=settings.model, system_instruction=job.instructions()),
        http_options=llm_http_options(),
    )
    tools = [FunctionSchema(name=s.name, description=s.description, properties=s.properties, required=s.required)
             for s in job.tool_specs()]
    return _replay_agent(llm, LLMContext(tools=ToolsSchema(standard_tools=tools)))


def build_stt(agent_inputs: dict[str, Any], started_at: datetime) -> Any:
    """The recogniser a call on this head uses for this request: local Whisper with the menu's names as its hints.

    Refused with ORDER_AGENT_STT=groq: the head's hedged recogniser sends the clip to Groq first, and its answer may
    come from either model, so a replay would use the network and could not say which model heard it. Segments are
    never saved (ORDER_AGENT_SAVE_AUDIO is for real calls)."""
    settings = load_settings()
    if settings.stt == "groq":
        raise ValueError("ORDER_AGENT_STT=groq sends the clip to Groq: run audio tests with ORDER_AGENT_STT=local")
    settings = settings.model_copy(update={"save_audio": None})
    body = {"restaurant_id": agent_inputs.get("choice_id"), "goal": agent_inputs.get("fields")}
    now = started_at.astimezone(ZoneInfo("Asia/Karachi")).replace(tzinfo=None)
    brief, menu_names = brief_for_call(body, settings, now, RESTAURANTS)
    return head_stt(settings, brief, menu_names)
