"""Fakes shared by the LiveKit head's unit tests (spec 011): a scripted LLM, a text output that records what the
page would show, a small Job and recording hooks. No network, no real model."""

import asyncio
import json
from datetime import datetime

from livekit.agents import llm
from livekit.agents.llm import ChatChunk, ChoiceDelta, FunctionToolCall
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS
from livekit.agents.voice import io

from order_agent.controller.job import Job, OnceLine
from order_agent.controller.tools import ToolOutcome
from order_agent.controller.toolspecs import ToolSpec

NOW = datetime(2026, 12, 11, 10, 0)


def text(content: str) -> ChatChunk:
    return ChatChunk(id="chunk", delta=ChoiceDelta(role="assistant", content=content))


def call(name: str, args: dict, call_id: str = "call-1", extra: dict | None = None) -> ChatChunk:
    return ChatChunk(id="chunk", delta=ChoiceDelta(role="assistant", tool_calls=[
        FunctionToolCall(name=name, arguments=json.dumps(args), call_id=call_id, extra=extra)]))


class _ScriptedStream(llm.LLMStream):
    def __init__(self, fake, *, chat_ctx, tools, conn_options, script):
        super().__init__(fake, chat_ctx=chat_ctx, tools=tools, conn_options=conn_options)
        self._script = script

    async def _run(self) -> None:
        delay, chunks = self._script
        if delay:
            await asyncio.sleep(delay)
        for chunk in chunks:
            if isinstance(chunk, (int, float)):
                await asyncio.sleep(chunk)  # a gap in the stream
            else:
                self._event_ch.send_nowait(chunk)


class ScriptedLLM(llm.LLM):
    """Answers each chat request with the next script: (delay_secs, [chunks; a number is a gap in seconds]); an empty reply once scripts run out.
    Records each request's chat context and tool names."""

    def __init__(self, scripts=()) -> None:
        super().__init__()
        self.scripts = list(scripts)
        self.requests: list[tuple[llm.ChatContext, list[str]]] = []

    def chat(self, *, chat_ctx, tools=None, conn_options=DEFAULT_API_CONNECT_OPTIONS, **_kwargs):
        self.requests.append((chat_ctx.copy(), [t.id for t in (tools or [])]))
        script = self.scripts.pop(0) if self.scripts else (0, [])
        return _ScriptedStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options, script=script)


class TextCapture(io.TextOutput):
    """The agent's transcription output (what the page shows): ("text", chunk) and ("flush",) in order."""

    def __init__(self) -> None:
        super().__init__(label="capture", next_in_chain=None)
        self.items: list[tuple] = []

    async def capture_text(self, text: str) -> None:
        self.items.append(("text", text))

    def flush(self) -> None:
        self.items.append(("flush",))

    def segments(self) -> list[str]:
        """The text of each flushed segment, in order."""
        out, current = [], ""
        for item in self.items:
            if item[0] == "text":
                current += item[1]
            elif current:
                out.append(current)
                current = ""
        if current:
            out.append(current)
        return out

    @property
    def text(self) -> str:
        return "".join(i[1] for i in self.items if i[0] == "text")


PRICE_SPEC = ToolSpec(name="set_price", description="Record a price.",
                      properties={"price": {"type": "integer"}}, required=["price"])
PLAN_SPEC = ToolSpec(name="plan_order", description="Plan the order.", properties={}, required=[])
END_SPEC = ToolSpec(name="end_call", description="End the call.",
                    properties={"outcome": {"type": "string"}}, required=["outcome"])


class FakeReport:
    def __init__(self, outcome, reason, transcript):
        self.outcome, self.reason, self.transcript = outcome, reason, list(transcript)


class FakeJob(Job):
    """A tiny job: set_price notes a price (refuses one below 10), plan_order appears after the first price,
    end_call ends the call; one once-line, "Goodbye now.", ends it too."""

    job_id = "fake"
    role = "calling"
    opening = None
    unavailable_line = "Sorry, I have to go now."

    def __init__(self, ack: str | None = None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.said_lines: list[tuple[str, bool]] = []
        self.speaking_lines: list[str] = []  # sentences about to be spoken; said_lines: what was played
        self.heard_lines: list[str] = []
        self.priced = False
        self.ack = ack
        self.end_after_line = None

    def instructions(self) -> str:
        return "You are a test agent."

    def tool_specs(self):
        return (PRICE_SPEC, END_SPEC) + ((PLAN_SPEC,) if self.priced else ())

    async def dispatch(self, tool, arguments):
        self.calls.append((tool, dict(arguments or {})))
        if tool == "set_price":
            if (arguments or {}).get("price", 0) < 10:
                return ToolOutcome(ok=False, message="Refused: that price is too low; ask again.")
            self.priced = True
            return ToolOutcome(ok=True, message="Price noted.")
        if tool == "end_call":
            return ToolOutcome(ok=True, message="Call ended.", run_llm=False, ended=True, end=("done", "test ended"))
        return ToolOutcome(ok=True, message="ok")

    def nudge_text(self) -> str:
        return "Say something."

    def heard(self, text):
        self.heard_lines.append(text)

    def speaking(self, text):
        self.speaking_lines.append(text)

    def said(self, text, *, spoken=True):
        self.said_lines.append((text, spoken))

    def once_lines(self):
        return (OnceLine("Goodbye now.", lambda: self.end_after_line("done", "said goodbye")),)

    def acknowledgement(self, tools, call_over):
        return None if call_over or "end_call" in tools else self.ack

    def bind(self, end_after_line):
        self.end_after_line = end_after_line

    def build_report(self, outcome, reason, transcript, started_at, ended_at):
        return FakeReport(outcome, reason, transcript)

    def dropped_reason(self) -> str:
        return "the caller hung up"

    def result_message(self, report) -> dict:
        return {"type": "call_result", "outcome": report.outcome}


class RecordingHooks:
    def __init__(self) -> None:
        self.log: list = []
        self.hangup_gate: asyncio.Event | None = None

    async def inject(self, text):
        self.log.append(("inject", text))

    async def hangup(self):
        self.log.append(("hangup",))
        if self.hangup_gate is not None:
            await self.hangup_gate.wait()


def written_reports(monkeypatch):
    """Replace write_report in controller.session and return the list each report is recorded in."""
    from pathlib import Path

    from order_agent.controller import session as session_module

    reports = []

    def write(report, out_dir: Path) -> Path:
        reports.append(report)
        return out_dir / f"report-{len(reports)}.json"

    monkeypatch.setattr(session_module, "write_report", write)
    return reports


async def settle(rounds: int = 20) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0)
