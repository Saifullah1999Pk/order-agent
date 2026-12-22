"""The restaurant job (spec 011, T009): RestaurantOrderJob reproduces today's texts and decisions.

The texts are checked against the T002 parity snapshot (tests/data/parity/restaurant_job_snapshot.json), which was
generated from the unchanged CallController.
"""
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from order_agent.controller.job import Opening
from order_agent.controller.speech import looks_like_code
from order_agent.jobs.restaurant_order.job import OPENING_TEXT, RestaurantOrderJob
from order_agent.model.brief import load_brief
from order_agent.model.report import CallReport, TranscriptLine
from order_agent.model.restaurant import brief_from_restaurant, load_restaurant

ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT = json.loads((ROOT / "tests" / "data" / "parity" / "restaurant_job_snapshot.json").read_text(encoding="utf-8"))
FIXED_NOW = datetime(2026, 12, 10, 19, 30)  # as in tests/test_jobs_parity.py
NOW = datetime(2026, 11, 23, 19, 30)


def _spec(spec) -> dict:
    return {"name": spec.name, "description": spec.description, "properties": spec.properties,
            "required": list(spec.required)}


def _texts(job: RestaurantOrderJob) -> dict:
    return json.loads(json.dumps({
        "instructions": job.instructions(), "tool_specs": [_spec(s) for s in job.tool_specs()],
        "nudge_text": job.nudge_text(), "opening_text": job.opening.text, "stt_hint": job.stt_hint(),
    }))


def test_restaurant_job_role_and_opening(brief):
    job = RestaurantOrderJob(brief)
    assert job.job_id == "restaurant_order"
    assert job.role == "calling"
    assert job.opening == Opening(3.0, OPENING_TEXT)
    assert OPENING_TEXT == SNAPSHOT["opening_text"]


def test_restaurant_job_texts_match_snapshot():
    for name, expected in SNAPSHOT["briefs"].items():
        assert _texts(RestaurantOrderJob(load_brief(ROOT / name))) == expected, name
    for name, expected in SNAPSHOT["restaurants"].items():
        restaurant = load_restaurant(ROOT / name)
        brief = brief_from_restaurant(restaurant, restaurant.goal, FIXED_NOW)
        job = RestaurantOrderJob(brief, restaurant.item_names())
        assert _texts(job) == expected, name
        assert any(s.name == "plan_order" for s in job.tool_specs()), name  # menu mode adds plan_order
    goodbyes = SNAPSHOT["goodbyes"]
    once = [line.text for line in RestaurantOrderJob(load_brief(ROOT / "briefs" / "example.yaml")).once_lines()]
    assert once == [goodbyes["over_budget"], goodbyes["mismatch"], goodbyes["order"], goodbyes["no_prices"]]


async def test_dispatch_unknown_tool_is_refusal_not_raise(brief):
    job = RestaurantOrderJob(brief, now=NOW)
    out = await job.dispatch("frobnicate", {})
    assert (out.ok, out.message, out.end) == (False, "Refused: unknown tool 'frobnicate'.", None)
    for arguments in (None, "not a dict", 42):
        bad = await job.dispatch("add_item", arguments)
        assert bad.ok is False and bad.message.startswith("Refused:")


async def _confirmed(brief) -> RestaurantOrderJob:
    job = RestaurantOrderJob(brief, now=NOW)
    job.heard("Biryani is Rs 900; delivery Rs 150; total Rs 1950. No tax, no minimum order. Delivery takes 45 minutes.")
    job.said("Deliver to House 12, Street 4, F-7/2, Islamabad; my number is 0300-0000000.")
    for tool, args in (("add_item", {"name": "chicken biryani", "quantity": 2, "unit_price_pkr": 900}),
                       ("set_fees", {"delivery_fee_pkr": 150, "tax_pkr": 0}), ("set_minimum_order", {"minimum_pkr": 0}),
                       ("confirm_order", {"quoted_total_pkr": 1950, "delivery_minutes": 45})):
        assert (await job.dispatch(tool, args)).ok, tool
    return job


async def test_dropped_reason_includes_confirmed_total(brief):
    assert RestaurantOrderJob(brief, now=NOW).dropped_reason() == "call ended without end_call"
    job = await _confirmed(brief)
    assert job.dropped_reason() == "call ended without end_call after the order was confirmed (total Rs 1950)"


async def test_successful_end_call_sets_end(brief):
    job = await _confirmed(brief)
    refused = await job.dispatch("end_call", {"outcome": "ordered"})
    assert refused.ok is False and refused.end is None
    job.said("Yes, please go ahead with the order.")  # spec 009: answer the restaurant before ending as ordered
    out =await job.dispatch("end_call", {"outcome": "ordered", "reason": "done"})
    assert (out.ok, out.run_llm, out.ended, out.end) == (True, False, True, ("ordered", "done"))
    assert out.as_payload() == {"ok": True, "message": out.message}


def test_build_report_returns_call_report_shape(brief):
    job = RestaurantOrderJob(brief, now=NOW)
    lines = [TranscriptLine(role="restaurant", text="Hello", at=NOW)]
    report = job.build_report("not_ordered", "x", lines, NOW, datetime(2026, 11, 23, 19, 31))
    assert isinstance(report, CallReport)
    assert (report.outcome, report.reason, report.items, report.started_at) == ("not_ordered", "x", [], NOW)
    assert [t.text for t in report.transcript] == ["Hello"]
    assert job.result_message(report)["type"] == "call_result"


def test_unavailable_line_is_fixed_text(brief, make_brief):
    line = RestaurantOrderJob(brief).unavailable_line
    assert isinstance(line, str) and line.strip()
    assert not looks_like_code(line)
    menu = make_brief(wanted=[], goal="BBQ dinner for two", restaurant="Bundu Khan", budget_pkr=Decimal("3000"))
    assert RestaurantOrderJob(menu).unavailable_line == line
