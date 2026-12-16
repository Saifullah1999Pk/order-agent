"""CallSession.finish() writes the report of any job (spec 011 T075a): a job whose report is not a CallReport supplies
its own one-paragraph summary (Job.summary); a job that supplies none (the restaurant job) keeps today's summary."""

from datetime import datetime
from pathlib import Path

from pydantic import BaseModel

from order_agent.controller.job import Job
from order_agent.controller.session import CallSession
from order_agent.jobs.restaurant_order.call import CallController
from order_agent.model.brief import load_brief
from order_agent.model.report import CallReport, summarise, write_report

NOW = datetime(2026, 12, 11, 10, 0)


class AnsweredReport(BaseModel):
    outcome: str
    reason: str
    questions: list[str]
    started_at: datetime
    ended_at: datetime


class FakeJob(Job):
    """An answering job whose report is not a CallReport."""

    job_id = "fake_answering"
    role = "answering"
    opening = None
    unavailable_line = "Sorry."

    def instructions(self) -> str:
        return "Answer."

    def tool_specs(self):
        return ()

    async def dispatch(self, tool, arguments):
        raise AssertionError("not used")

    def nudge_text(self) -> str:
        return "Say something."

    def heard(self, text):
        pass

    def build_report(self, outcome, reason, transcript, started_at, ended_at):
        return AnsweredReport(outcome=outcome, reason=reason, questions=["price of naan"],
                              started_at=started_at, ended_at=ended_at)

    def summary(self, report: AnsweredReport) -> str:
        return f"The caller asked {len(report.questions)} question(s) ({report.outcome})."

    def dropped_reason(self) -> str:
        return "the caller hung up"

    def result_message(self, report) -> dict:
        return {}


async def test_finish_writes_a_non_restaurant_report_with_the_jobs_summary(tmp_path):
    session = CallSession(FakeJob(), reports_dir=tmp_path, now=NOW)
    path = await session.finish("answered", "the caller said goodbye")
    assert path == tmp_path / "20261211-100000.json"
    saved = AnsweredReport.model_validate_json(path.read_text(encoding="utf-8"))
    assert saved == session.report and saved.questions == ["price of naan"]
    assert path.with_suffix(".txt").read_text(encoding="utf-8") == "The caller asked 1 question(s) (answered).\n"


async def test_drop_writes_a_non_restaurant_report(tmp_path):
    session = CallSession(FakeJob(), reports_dir=tmp_path, now=NOW)
    path = await session.drop()
    assert session.report.outcome == "call_dropped" and session.report.reason == "the caller hung up"
    assert path.with_suffix(".txt").read_text(encoding="utf-8") == "The caller asked 1 question(s) (call_dropped).\n"


def test_job_summary_default_is_none():
    """No summary of its own: the session writes the report's standard summary (the restaurant job's today)."""
    assert Job.summary(object(), object()) is None


async def test_restaurant_report_keeps_todays_summary(tmp_path):
    controller = CallController(load_brief("evals/briefs/happy_path.yaml"), reports_dir=tmp_path, now=NOW)
    path = await controller.finish("not_ordered", "the restaurant is closed")
    report = CallReport.model_validate_json(path.read_text(encoding="utf-8"))
    assert path.with_suffix(".txt").read_text(encoding="utf-8") == summarise(report) + "\n"


async def test_restaurant_write_still_goes_through_session_write_report_with_two_arguments(tmp_path, monkeypatch):
    """Existing tests replace write_report in controller/session.py with a two-argument recorder: it still works."""
    from order_agent.controller import session as session_module

    written = []

    def write(report, out_dir: Path) -> Path:
        written.append(report)
        return out_dir / "x.json"

    monkeypatch.setattr(session_module, "write_report", write)
    controller = CallController(load_brief("evals/briefs/happy_path.yaml"), reports_dir=tmp_path, now=NOW)
    assert await controller.finish("not_ordered", "closed") == tmp_path / "x.json"
    assert len(written) == 1


def test_write_report_takes_a_given_summary(tmp_path):
    report = AnsweredReport(outcome="answered", reason="bye", questions=[], started_at=NOW, ended_at=NOW)
    path = write_report(report, tmp_path, summary="Asked nothing.")
    assert path.with_suffix(".txt").read_text(encoding="utf-8") == "Asked nothing.\n"
