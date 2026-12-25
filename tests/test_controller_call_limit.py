"""A job's call limit (spec 015 call-limit, research R4): ``max_call_secs`` after the channel opens, the session asks
the agent for the job's ``time_limit_line`` and ends the call as "time_limit", also when the line is never said."""

import asyncio
from datetime import datetime

import pytest
from pydantic import BaseModel

from order_agent.controller import session as session_module
from order_agent.controller.job import Job
from order_agent.controller.session import CallSession

NOW = datetime(2026, 12, 26, 19, 0)


class Report(BaseModel):
    outcome: str
    reason: str
    started_at: datetime
    ended_at: datetime


class LimitedJob(Job):
    job_id = "limited"
    role = "answering"
    opening = None
    unavailable_line = "Sorry."

    def __init__(self, limit):
        self._limit = limit

    @property
    def max_call_secs(self):
        return self._limit

    @property
    def time_limit_line(self):
        return "Time is up, goodbye."

    def instructions(self):
        return "Answer."

    def tool_specs(self):
        return ()

    async def dispatch(self, tool, arguments):
        raise AssertionError("not used")

    def nudge_text(self):
        return "Say something."

    def heard(self, text):
        pass

    def build_report(self, outcome, reason, transcript, started_at, ended_at):
        return Report(outcome=outcome, reason=reason, started_at=started_at, ended_at=ended_at)

    def summary(self, report):
        return report.outcome

    def dropped_reason(self):
        return "left"

    def result_message(self, report):
        return {}


class Hooks:
    def __init__(self):
        self.injected, self.hung_up = [], 0

    async def inject(self, text):
        self.injected.append(text)

    async def hangup(self):
        self.hung_up += 1


@pytest.fixture(autouse=True)
def short_grace(monkeypatch):
    monkeypatch.setattr(session_module, "TIME_LIMIT_GRACE_SECS", 0.1)


def test_jobs_have_no_limit_by_default():
    class Plain(LimitedJob):
        max_call_secs = Job.max_call_secs
        time_limit_line = Job.time_limit_line

    job = Plain(None)
    assert job.max_call_secs is None and job.time_limit_line == "Sorry."


async def test_at_the_limit_the_line_is_asked_for_and_the_call_ends(tmp_path):
    hooks = Hooks()
    session = CallSession(LimitedJob(0.05), reports_dir=tmp_path, now=NOW, hooks=hooks)
    session.channel_opened()
    await asyncio.sleep(0.3)
    assert len(hooks.injected) == 1 and '"Time is up, goodbye."' in hooks.injected[0]
    assert session.report.outcome == "time_limit" and "0.05" in session.report.reason
    assert hooks.hung_up == 1


async def test_no_limit_no_timer(tmp_path):
    hooks = Hooks()
    session = CallSession(LimitedJob(None), reports_dir=tmp_path, now=NOW, hooks=hooks)
    session.channel_opened()
    await asyncio.sleep(0.2)
    assert hooks.injected == [] and session.report is None


async def test_a_call_that_ended_first_is_left_alone(tmp_path):
    hooks = Hooks()
    session = CallSession(LimitedJob(0.05), reports_dir=tmp_path, now=NOW, hooks=hooks)
    session.channel_opened()
    await session.finish("answered", "the caller said goodbye")
    await asyncio.sleep(0.3)
    assert hooks.injected == [] and session.report.outcome == "answered" and hooks.hung_up == 0


async def test_the_line_said_in_the_grace_ends_the_call_through_the_line(tmp_path):
    hooks = Hooks()
    session = CallSession(LimitedJob(0.05), reports_dir=tmp_path, now=NOW, hooks=hooks)
    session.channel_opened()
    await asyncio.sleep(0.07)
    await session.finish("time_limit", "the line was said")  # as the job's once-line would
    await asyncio.sleep(0.2)
    assert session.report.reason == "the line was said" and hooks.hung_up == 0


async def test_a_dropped_call_never_hears_the_limit_even_if_its_report_fails(tmp_path, monkeypatch):
    hooks = Hooks()
    session = CallSession(LimitedJob(0.05), reports_dir=tmp_path, now=NOW, hooks=hooks)
    session.channel_opened()

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(session_module, "write_report", broken)
    with pytest.raises(OSError):
        await session.drop()
    await asyncio.sleep(0.3)
    assert hooks.injected == [] and hooks.hung_up == 0
