"""The job's framework-free tools as LiveKit tools (spec 011, contracts/job-interface.md "Tool binding", research R3).

Each ToolSpec becomes a raw-schema function tool built at runtime, so a new job (or MCP tools wrapped by a job) needs
no code here. The handler runs the call through CallSession.perform (the job's own checks; a refusal is a normal
result that tells the LLM what to try instead, never a ToolError) and returns a ToolResult whose reply_required is
the outcome's run_llm: False only for a successful end_call, so no LLM request follows it.

After each tool call the job's tool specs are read again; a change (menu mode adds plan_order) is applied with
Agent.update_tools.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping

from livekit.agents import Agent, RunContext, function_tool
from livekit.agents.llm import RawFunctionTool, ToolResult

from order_agent.controller.session import CallSession
from order_agent.controller.tools import ToolOutcome
from order_agent.controller.toolspecs import ToolSpec


# The caller spoke over the words said just before this tool call. The reply to them decides again.
CUT_OFF = ToolOutcome(ok=False, run_llm=False, message=(
    "Not done: the caller spoke before you finished. Answer them first, then call this again if it is still right."))


def raw_schema(spec: ToolSpec) -> dict:
    return {
        "name": spec.name,
        "description": spec.description,
        "parameters": {"type": "object", "properties": spec.properties, "required": list(spec.required)},
    }


def tool_result(outcome: ToolOutcome) -> ToolResult:
    """The outcome as the LLM reads it: the same {"ok", "message"} payload the Pipecat head sends, as JSON text
    (LiveKit would otherwise send Python's repr of the dict)."""
    return ToolResult(json.dumps(outcome.as_payload()), reply_required=outcome.run_llm)


class JobTools:
    """The call's LiveKit tools, rebuilt when the job's tool specs change.

    ``on_call(name, ctx)`` runs before each tool call (the agent uses it to note a turn's first tool and say the
    job's "Okay."). ``ready(ctx)`` is awaited next; when it says False the tool is not run (CUT_OFF).
    """

    def __init__(self, call: CallSession, on_call: Callable[[str, RunContext], None] | None = None,
                 ready: Callable[[RunContext], Awaitable[bool]] | None = None) -> None:
        self._call = call
        self._on_call = on_call
        self._ready = ready
        self._agent: Agent | None = None
        self._pending: set[asyncio.Task] = set()
        self._specs = call.tool_specs()
        self.tools: list[RawFunctionTool] = [self._build(spec) for spec in self._specs]

    def bind(self, agent: Agent) -> None:
        """The agent whose tools update_tools replaces when the specs change."""
        self._agent = agent

    def _build(self, spec: ToolSpec) -> RawFunctionTool:
        async def handler(raw_arguments: dict[str, object], ctx: RunContext) -> ToolResult:
            if self._on_call is not None:
                self._on_call(spec.name, ctx)
            if self._ready is not None and not await self._ready(ctx):
                return tool_result(CUT_OFF)
            outcome = await self._perform(spec.name, raw_arguments)
            await self.refresh()
            return tool_result(outcome)

        return function_tool(handler, raw_schema=raw_schema(spec))

    async def _perform(self, name: str, arguments: Mapping | None) -> ToolOutcome:
        """CallSession.perform, returning as soon as it replies. On a successful end it replies first, then writes
        the report and hangs up; the hang-up waits for queued speech (this turn included), so it runs on after the
        tool has returned instead of holding the tool's reply."""
        replied: asyncio.Future[ToolOutcome] = asyncio.get_running_loop().create_future()

        async def reply(outcome: ToolOutcome) -> None:
            if not replied.done():
                replied.set_result(outcome)

        task = asyncio.ensure_future(self._call.perform(name, arguments, reply=reply))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)
        await asyncio.wait({task, replied}, return_when=asyncio.FIRST_COMPLETED)
        return replied.result() if replied.done() else task.result()

    async def refresh(self) -> bool:
        """Read the job's tool specs again; on a change rebuild the tools and give them to the agent."""
        specs = self._call.tool_specs()
        if specs == self._specs:
            return False
        self._specs = specs
        self.tools = [self._build(spec) for spec in specs]
        if self._agent is not None:
            await self._agent.update_tools(self.tools)
        return True
