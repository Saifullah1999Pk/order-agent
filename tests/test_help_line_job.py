"""The help-line job (spec 011 T081, User Story 2): the answering role, grounded answers, its report, its page card and
its registry entry. Framework-free."""

import subprocess
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from order_agent.controller.job import Job
from order_agent.controller.session import CallSession
from order_agent.jobs.help_line.job import CLOSING_LINE, HelpLineJob
from order_agent.jobs.help_line.report import HelpLineReport, Lookup
from order_agent.jobs.registry import CallRequest, JobRegistry
from order_agent.model.report import TranscriptLine
from order_agent.model.restaurant import list_restaurants, load_restaurant

RESTAURANTS = Path("restaurants")
NOW = datetime(2026, 12, 11, 20, 0)
AT = datetime(2026, 12, 11, 20, 1)


@pytest.fixture
def bundu():
    return load_restaurant(RESTAURANTS / "bundu_khan.yaml")


@pytest.fixture
def job(bundu):
    return HelpLineJob(bundu, clock=lambda: AT)


def test_role_answering_and_no_opening(job):
    assert Job in type(job).__mro__  # jobs subclass Job (data-model.md)
    assert job.job_id == "help_line" and job.role == "answering" and job.opening is None
    assert job.unavailable_line and "goodbye" in job.unavailable_line.lower()
    assert [s.name for s in job.tool_specs()] == ["lookup_menu", "end_call"]
    assert job.stt_hint().startswith("Restaurant order: chicken tikka, ") and "(half)" not in job.stt_hint()


def test_instructions_ground_answers_in_lookups(job, bundu):
    text = job.instructions()
    assert "Bundu Khan" in text and "lookup_menu" in text and "end_call" in text
    assert "not on the menu" in text and CLOSING_LINE.format(name="Bundu Khan") in text
    for section in ("BBQ", "Karahi", "Breads", "Drinks"):
        assert section in text
    assert "45 minutes" in text
    prices = {f"{item.price_pkr:f}" for section in bundu.menu for item in section.items}
    prices |= {"150", "250", "1000"}
    assert [p for p in prices if p in text] == []  # every price comes from a lookup, never from the prompt
    assert job.nudge_text() and "lookup_menu" in job.nudge_text()


async def test_report_shape(job):
    await job.dispatch("lookup_menu", {"query": "malai boti"})
    assert job.spoken_text("Malai boti is 900 rupees.") == ""
    assert job.spoken_text("Malai boti is 790 rupees.") == "Malai boti is 790 rupees."
    transcript = [TranscriptLine(role="restaurant", text="How much is malai boti?", at=NOW),
                  TranscriptLine(role="agent", text="Malai boti is 790 rupees.", at=AT)]
    report = job.build_report("answered", "the caller said goodbye", transcript, NOW, AT)
    assert isinstance(report, HelpLineReport)
    assert set(HelpLineReport.model_fields) == {"outcome", "reason", "restaurant_id", "lookups", "blocked_sentences",
                                                "transcript", "started_at", "ended_at"}
    assert (report.outcome, report.reason, report.restaurant_id) == ("answered", "the caller said goodbye", "bundu_khan")
    assert report.lookups == [Lookup(query="malai boti", found=True, item="malai boti", price_pkr=Decimal("790"), at=AT)]
    assert report.blocked_sentences == ["Malai boti is 900 rupees."]
    assert [(line.role, line.text) for line in report.transcript] == [
        ("caller", "How much is malai boti?"), ("agent", "Malai boti is 790 rupees.")]
    assert (report.started_at, report.ended_at) == (NOW, AT)
    summary = job.summary(report)
    assert "Bundu Khan" in summary and "(answered)" in summary and "malai boti (Rs 790)" in summary
    assert "1 sentence" in summary and summary.endswith("Reason: the caller said goodbye")
    with pytest.raises(ValueError):
        job.build_report("ordered", "x", [], NOW, AT)  # not a help-line outcome


async def test_dropped_report_keeps_lookups(job, tmp_path):
    session = CallSession(job, reports_dir=tmp_path, now=NOW)
    await session.perform("lookup_menu", {"query": "naan"})
    await session.perform("lookup_menu", {"query": "chicken biryani"})
    session.restaurant_spoke("Okay, thanks.")
    path = await session.drop()
    saved = HelpLineReport.model_validate_json(path.read_text(encoding="utf-8"))
    assert saved.outcome == "call_dropped"
    assert saved.reason == "the caller hung up before saying goodbye, after 2 lookup(s)"
    assert [lk.query for lk in saved.lookups] == ["naan", "chicken biryani"]
    assert [(line.role, line.text) for line in saved.transcript] == [("caller", "Okay, thanks.")]
    assert "(call_dropped)" in path.with_suffix(".txt").read_text(encoding="utf-8")


async def test_result_message_lists_lookups_in_contract_shape(job):
    for query in ("malai boti", "chicken biryani", "BBQ", "delivery fee"):
        await job.dispatch("lookup_menu", {"query": query})
    job.spoken_text("That comes to Rs 1,580.")
    report = job.build_report("answered", "the caller said goodbye", [], NOW, AT)
    card = job.result_message(report)
    assert card == {
        "type": "call_result", "job_id": "help_line", "outcome": "answered", "title": "Questions answered",
        "reason": "the caller said goodbye",
        "lines": [
            {"text": "malai boti", "amount_pkr": "790"},
            {"text": "chicken biryani: not on the menu", "amount_pkr": None},
            {"text": "BBQ (menu section)", "amount_pkr": None},
            {"text": "delivery fee", "amount_pkr": "150"},
        ],
        "summary": [{"label": "Lookups", "value": "4"}, {"label": "Sentences blocked", "value": "1"}],
    }
    dropped = job.result_message(job.build_report("call_dropped", "hung up", [], NOW, AT))
    assert dropped["title"] == "The call ended early"


async def test_closing_line_ends_the_call_only_after_the_callers_goodbye(job):
    ended = []
    job.bind(lambda outcome, reason: ended.append((outcome, reason)) or True)
    [line] = job.once_lines()
    assert line.text == CLOSING_LINE.format(name="Bundu Khan")
    assert line.on_said() is False and ended == []  # the caller has not said goodbye: ignored
    job.heard("Thank you, bye.")
    assert line.on_said() is not False and ended == [("answered", "the caller said goodbye")]
    refused = await job.dispatch("end_call", {"reason": "goodbye"})
    assert not refused.ok and refused.end is None  # already ended by the closing line


async def test_end_call_accepted_when_the_closing_line_was_said_but_could_not_end_the_call(job):
    job.bind(lambda outcome, reason: False)  # nothing to hang up with
    [line] = job.once_lines()
    assert line.on_said() is False and not job.tools.closing_said  # before the goodbye it does not count
    job.heard("Thank you, bye.")
    assert line.on_said() is False and job.tools.closing_said
    assert (await job.dispatch("end_call", {"reason": "bye"})).end == ("answered", "bye")


async def test_whole_menu_lookup_in_the_card_and_summary(job):
    await job.dispatch("lookup_menu", {"query": "menu"})
    report = job.build_report("answered", "bye", [], NOW, AT)
    assert job.result_message(report)["lines"] == [{"text": "whole menu", "amount_pkr": None}]
    assert "Looked up 1 thing(s): whole menu." in job.summary(report)


def test_instructions_name_every_dish_and_say_the_closing_line_first(job):
    text = job.instructions()
    assert "name every dish" in text and "size" in text
    assert "before you call end_call" in text


def test_registry_lists_help_line_with_empty_fields_and_menu_choices():
    registry = JobRegistry(RESTAURANTS)
    assert [d.job_id for d in registry.descriptors()] == ["restaurant_order", "help_line", "talk_to_order"]
    restaurant, help_line = registry.page_data(NOW)
    assert set(help_line) == {"job_id", "title", "help", "choices", "fields", "defaults"}
    assert (help_line["job_id"], help_line["title"]) == ("help_line", "Restaurant help line")
    assert help_line["help"] and help_line["fields"] == []
    assert help_line["choices"] == restaurant["choices"]  # the same restaurants, menus and facts
    assert help_line["defaults"] == {c["id"]: {} for c in help_line["choices"]}

    body = {"job_id": "help_line", "choice_id": "bundu_khan", "fields": {}}
    request = registry.parse_request(body, NOW)
    assert request == CallRequest(job_id="help_line", choice_id="bundu_khan", fields={})
    assert registry.parse_request({"job_id": "help_line", "choice_id": "bundu_khan"}, NOW) == request
    for bad in ({"job_id": "help_line", "choice_id": "nowhere"}, {"job_id": "help_line"},
                {"job_id": "help_line", "choice_id": "bundu_khan", "fields": {"what": "x"}}):
        with pytest.raises(ValueError):
            registry.parse_request(bad, NOW)
    job = registry.create(request, NOW, None)
    assert isinstance(job, HelpLineJob) and job.restaurant.id == "bundu_khan"
    assert {r.id for r in list_restaurants(RESTAURANTS)} == {c["id"] for c in help_line["choices"]}


def test_help_line_imports_no_framework():
    code = (
        "import sys\n"
        "import order_agent.jobs.help_line.job, order_agent.jobs.help_line.tools, order_agent.jobs.help_line.guard\n"
        "import order_agent.jobs.help_line.report, order_agent.model.menu_lookup\n"
        "bad = [m for m in ('pipecat', 'livekit', 'fastapi', 'order_agent.heads', 'order_agent.config') if m in sys.modules]\n"
        "assert not bad, bad\n"
    )
    result = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


# --- greeting first (spec 012 T022): the head's choice, off by default


def test_greeting_first_is_an_opening_at_once(bundu, job):
    greets = HelpLineJob(bundu, speaks_first=True)
    assert greets.opening.wait_secs == 0
    assert '"Hello, you have reached Bundu Khan. How can I help you?"' in greets.opening.text
    assert "The caller speaks first" in job.instructions() and "You speak first" not in job.instructions()
    assert "You speak first" in greets.instructions() and "The caller speaks first" not in greets.instructions()
    same = [line for line in job.instructions().splitlines() if "peaks first" not in line]
    assert same == [line for line in greets.instructions().splitlines() if "ou speak first" not in line]


def test_the_head_passes_the_choice_through_the_registry():
    registry = JobRegistry(RESTAURANTS)
    request = registry.parse_request({"job_id": "help_line", "choice_id": "bundu_khan"}, NOW)
    assert registry.create(request, NOW).opening is None
    assert registry.create(request, NOW, {"speaks_first": False}).opening is None
    assert registry.create(request, NOW, {"speaks_first": True}).opening is not None
