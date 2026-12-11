"""Our framework-free ToolSpecs as LiveKit raw-schema tools, ToolOutcome as ToolResult (spec 011 T031,
contracts/job-interface.md "Tool binding", research R3)."""

import asyncio
import json

from livekit.agents import Agent, AgentSession
from livekit.agents.llm import RawFunctionTool, ToolResult

from livekit_fakes import NOW, PRICE_SPEC, FakeJob, RecordingHooks, ScriptedLLM, call, settle, text, written_reports
from order_agent.controller.session import CallSession
from order_agent.controller.tools import ToolOutcome
from order_agent.heads.livekit.tools import JobTools, raw_schema, tool_result


def _call_session(tmp_path, job=None, hooks=None) -> CallSession:
    return CallSession(job or FakeJob(), reports_dir=tmp_path, now=NOW, hooks=hooks)


async def _run(session_obj: CallSession, scripts, user_input="The price is 500."):
    """One text-mode turn: an AgentSession with the job's tools and a scripted LLM."""
    fake = ScriptedLLM(scripts)
    tools = JobTools(session_obj)
    agent = Agent(instructions=session_obj.instructions, tools=tools.tools)
    tools.bind(agent)
    lk = AgentSession(llm=fake, max_tool_steps=10)
    await lk.start(agent)
    result = await lk.run(user_input=user_input)
    return lk, agent, fake, result


def test_toolspec_becomes_raw_schema_tool(tmp_path):
    tools = JobTools(_call_session(tmp_path))
    by_name = {t.id: t for t in tools.tools}
    assert set(by_name) == {"set_price", "end_call"}
    tool = by_name["set_price"]
    assert isinstance(tool, RawFunctionTool)
    expected = {"name": "set_price", "description": "Record a price.",
                "parameters": {"type": "object", "properties": {"price": {"type": "integer"}}, "required": ["price"]}}
    assert raw_schema(PRICE_SPEC) == expected
    assert tool.info.raw_schema == expected


def test_outcome_becomes_tool_result_with_reply_required():
    result = tool_result(ToolOutcome(ok=True, message="Price noted."))
    assert isinstance(result, ToolResult)
    assert json.loads(result.output) == {"ok": True, "message": "Price noted."}  # JSON text, as the LLM reads it
    assert result.reply_required is True


async def test_successful_end_call_sets_reply_required_false(tmp_path, monkeypatch):
    reports = written_reports(monkeypatch)
    hooks = RecordingHooks()
    hooks.hangup_gate = asyncio.Event()  # a hang-up that waits for queued speech must not hold the tool's reply
    s = _call_session(tmp_path, hooks=hooks)
    lk, _agent, fake, result = await _run(s, [(0, [call("end_call", {"outcome": "done"})])])
    outputs = [e.item for e in result.events if e.type == "function_call_output"]
    assert len(outputs) == 1 and outputs[0].reply_required is False
    assert json.loads(outputs[0].output) == {"ok": True, "message": "Call ended."}
    assert len(fake.requests) == 1  # no LLM request after a successful end_call
    await settle()
    assert [r.outcome for r in reports] == ["done"] and hooks.log == [("hangup",)]  # reply, then report, then hang-up
    hooks.hangup_gate.set()
    await lk.aclose()


async def test_refusal_is_a_normal_result_not_tool_error(tmp_path):
    s = _call_session(tmp_path)
    lk, _agent, fake, result = await _run(s, [(0, [call("set_price", {"price": 5})]), (0, [text("What was the price again?")])])
    outputs = [e.item for e in result.events if e.type == "function_call_output"]
    assert len(outputs) == 1
    assert outputs[0].is_error is False and outputs[0].reply_required is True
    assert "Refused: that price is too low" in outputs[0].output
    assert len(fake.requests) == 2  # the LLM answers the refusal
    await lk.aclose()


async def test_tool_specs_reread_after_round_and_update_tools_called(tmp_path):
    s = _call_session(tmp_path)
    lk, agent, fake, _ = await _run(s, [(0, [call("set_price", {"price": 500})]), (0, [text("Noted, thank you.")])])
    assert "plan_order" not in fake.requests[0][1]
    assert {t.id for t in agent.tools} == {"set_price", "end_call", "plan_order"}  # update_tools after the round
    await lk.run(user_input="Anything else?")
    assert "plan_order" in fake.requests[-1][1]
    await lk.aclose()
