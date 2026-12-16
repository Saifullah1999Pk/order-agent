"""The generic CallSession (spec 011, T011), driven by an in-test FakeJob: nothing restaurant-specific."""
import asyncio
from datetime import datetime
from pathlib import Path

import pytest

from architecture import imported_modules
from order_agent.controller import session as session_module
from order_agent.controller.job import Job, OnceLine, Opening
from order_agent.controller.session import CallSession
from order_agent.controller.tools import ToolOutcome

NOW = datetime(2026, 12, 11, 10, 0)


class FakeReport:
    def __init__(self, outcome, reason, transcript):
        self.outcome, self.reason, self.transcript = outcome, reason, list(transcript)


class FakeJob(Job):
    job_id = "fake"
    role = "answering"
    unavailable_line = "Sorry, I can't help right now."

    def __init__(self, opening: Opening | None = None) -> None:
        self.opening = opening
        self.heard_lines: list[str] = []
        self.said_lines: list[tuple[str, bool]] = []
        self.events: list[str] = []
        self.end_after_line = None

    def instructions(self) -> str:
        return "Answer the caller."

    def tool_specs(self):
        return ()

    async def dispatch(self, tool, arguments):
        if tool == "finish":
            return ToolOutcome(ok=True, message="bye", run_llm=False, ended=True, end=("answered", "caller said goodbye"))
        return ToolOutcome(ok=True, message="noted")

    def nudge_text(self) -> str:
        return "Say something to the caller."

    def heard(self, text):
        self.heard_lines.append(text)

    def said(self, text, *, spoken=True):
        self.said_lines.append((text, spoken))

    def caller_turn_started(self):
        self.events.append("caller_turn_started")

    def llm_turn_started(self):
        self.events.append("llm_turn_started")

    def once_lines(self):
        return (OnceLine("Goodbye.", lambda: self.end_after_line("answered", "the agent said goodbye")),)

    def build_report(self, outcome, reason, transcript, started_at, ended_at):
        return FakeReport(outcome, reason, transcript)

    def dropped_reason(self) -> str:
        return "the caller hung up"

    def result_message(self, report) -> dict:
        return {"type": "fake_result"}

    def bind(self, end_after_line):
        self.end_after_line = end_after_line


class Hooks:
    def __init__(self, log: list) -> None:
        self.log = log
        self.on_hangup = None

    async def inject(self, text):
        self.log.append(("inject", text))

    async def hangup(self):
        self.log.append(("hangup",) if self.on_hangup is None else self.on_hangup())


class Gate:
    """A sleep that waits until released; records each delay asked for."""

    def __init__(self) -> None:
        self.event = asyncio.Event()
        self.delays: list[float] = []

    async def __call__(self, secs):
        self.delays.append(secs)
        await self.event.wait()


async def _no_sleep(_secs):
    return None


async def _settle():
    for _ in range(8):
        await asyncio.sleep(0)


@pytest.fixture
def written(monkeypatch, tmp_path):
    """write_report is still called from session.py: replace it there and record each report."""
    reports = []

    def write(report, out_dir: Path) -> Path:
        reports.append(report)
        return out_dir / f"report-{len(reports)}.json"

    monkeypatch.setattr(session_module, "write_report", write)
    return reports


def _session(tmp_path, job=None, log=None, **kwargs) -> CallSession:
    hooks = Hooks(log) if log is not None else None
    return CallSession(job or FakeJob(), reports_dir=tmp_path, now=NOW, hooks=hooks, **kwargs)


async def test_opening_injects_job_opening_text_after_wait(tmp_path, written):
    log, gate = [], Gate()
    s = _session(tmp_path, FakeJob(Opening(2.5, "Greet the caller.")), log, sleep=gate)
    assert s.opening_text == "Greet the caller."
    s.channel_opened()
    await _settle()
    assert gate.delays == [2.5] and log == []
    gate.event.set()
    await _settle()
    assert log == [("inject", "Greet the caller.")]


async def test_no_opening_when_job_opening_is_none(tmp_path, written):
    log, gate = [], Gate()
    s = _session(tmp_path, FakeJob(None), log, sleep=gate)
    assert s.opening_text is None
    s.channel_opened()
    gate.event.set()
    await _settle()
    assert gate.delays == [] and log == []


async def test_tool_end_sends_reply_then_report_then_hangup(tmp_path, written):
    log = []
    s = _session(tmp_path, log=log)

    async def reply(outcome):
        log.append(("reply", outcome.message, len(written)))

    out = await s.perform("finish", {}, reply=reply)
    assert out.end == ("answered", "caller said goodbye")
    assert log == [("reply", "bye", 0), ("hangup",)]
    assert [(r.outcome, r.reason) for r in written] == [("answered", "caller said goodbye")]
    assert s.finished and s.report is written[0]
    assert (await s.perform("note", {})).end is None and len(written) == 1


async def test_report_written_once_under_concurrent_ends(tmp_path, written):
    s = _session(tmp_path, log=[])
    paths = await asyncio.gather(s.finish("answered", "a"), s.drop(), s.finish("answered", "b"), s.drop())
    assert len(written) == 1 and len(set(paths)) == 1 and s.report_path == paths[0]


async def test_once_line_end_path_ends_call(tmp_path, written):
    log = []
    job = FakeJob()
    s = _session(tmp_path, job, log)
    (line,) = job.once_lines()
    assert line.on_said() is True
    await _settle()
    assert [(r.outcome, r.reason) for r in written] == [("answered", "the agent said goodbye")]
    assert log == [("hangup",)]
    assert line.on_said() is False  # the call has ended: ignored
    no_hooks = FakeJob()
    _session(tmp_path, no_hooks)
    assert no_hooks.once_lines()[0].on_said() is False  # nothing to hang up with: ignored


async def test_drop_writes_call_dropped_with_job_reason(tmp_path, written):
    s = _session(tmp_path)
    s.add_line("restaurant", "Hello?")
    await s.drop()
    assert [(r.outcome, r.reason) for r in written] == [("call_dropped", "the caller hung up")]
    assert [t.text for t in written[0].transcript] == ["Hello?"]


async def test_nudge_uses_job_nudge_text(tmp_path, written):
    log = []
    s = _session(tmp_path, log=log, sleep=_no_sleep)
    assert s.nudge_text == "Say something to the caller."
    s.llm_turn_started()
    decision = s.llm_turn_ended("")
    assert decision.nudge and decision.text == "Say something to the caller."
    await _settle()
    assert log == [("inject", "Say something to the caller.")]


async def test_timers_cancelled_before_hangup(tmp_path, written):
    log, gate = [], Gate()
    s = _session(tmp_path, FakeJob(Opening(3.0, "Greet.")), log, sleep=gate)
    s._hooks.on_hangup = lambda: ("hangup", s._opening.pending, s._nudge_scheduler.pending)
    s.channel_opened()
    s.llm_turn_started()
    s.llm_turn_ended("")  # schedules a nudge
    await _settle()
    await s.perform("finish", {})
    assert log == [("hangup", False, False)]
    gate.event.set()
    await _settle()
    assert log == [("hangup", False, False)]


async def test_lines_and_turns_reach_the_job(tmp_path, written):
    job = FakeJob()
    s = _session(tmp_path, job)
    assert job.end_after_line == s.end_after_line
    s.restaurant_spoke("Do you have biryani?")
    s.llm_turn_started()
    s.llm_turn_ended("Yes, we do.")
    s.agent_spoke("Yes, we do.")
    assert job.events == ["caller_turn_started", "llm_turn_started"]
    assert job.heard_lines == ["Do you have biryani?"]
    assert job.said_lines == [("Yes, we do.", False), ("Yes, we do.", True)]
    assert [(t.role, t.text) for t in s.transcript] == [("restaurant", "Do you have biryani?"), ("agent", "Yes, we do.")]
    assert s.acknowledgement(["note"]) is None and s.after_acknowledgement("Sure.") == "Sure."  # the defaults


def test_session_module_imports_no_restaurant_code():
    source = Path(session_module.__file__).read_text(encoding="utf-8")
    names = imported_modules(source, "order_agent.controller")
    banned = ("order_agent.model.rules", "order_agent.model.brief", "order_agent.jobs")
    assert [n for n in names if any(n == b or n.startswith(b + ".") for b in banned)] == []


# --- an opening with an exact line (spec 012 review I1)

LINE = Opening(0.0, "Say hello.", line="Hello, how can I help you?")


async def _line_session(tmp_path, log, says_lines=True):
    s = _session(tmp_path, FakeJob(LINE), log, sleep=lambda _secs: asyncio.sleep(0))
    if says_lines:
        async def say_line(text):
            log.append(("say", text))
            return text
        s._hooks.say_line = say_line
    return s


async def test_a_head_that_can_say_the_line_says_it_without_the_llm(tmp_path, written):
    log = []
    s = await _line_session(tmp_path, log)
    s.restaurant_spoke()  # a noise on the line: it is no reason not to greet
    s.channel_opened()
    s.restaurant_spoke()
    await _settle()
    assert log == [("say", LINE.line)]
    assert [(line.role, line.text) for line in s.transcript] == [("agent", LINE.line)]


async def test_recognised_words_come_before_the_line(tmp_path, written):
    log = []
    s = await _line_session(tmp_path, log)
    s.channel_opened()
    s.add_line("restaurant", "Hello? How much is the naan?")  # the normal turn flow answers it
    await _settle()
    assert log == []


async def test_other_heads_ask_the_llm_for_it(tmp_path, written):
    log = []
    s = await _line_session(tmp_path, log, says_lines=False)
    s.channel_opened()
    await _settle()
    assert log == [("inject", "Say hello.")]
