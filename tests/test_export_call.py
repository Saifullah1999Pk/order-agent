"""export_call: a saved call report as a voiceregress call record (the format is voiceregress's schemas/call-record-v1.json)."""

import json

import pytest

from export_call import main
from order_agent.evaltools.export_call import ExportError, export

REPORT = {
    "outcome": "ordered", "reason": "done",
    "tool_events": [
        {"tool": "set_fees", "args": {"delivery_fee_pkr": "150", "tax_pkr": None, "corrected": False}, "ok": True, "message": "Recorded",
         "at": "2026-12-18T10:45:06.500000"},
        {"tool": "plan_order", "args": {"items": [{"name": "karahi", "quantity": 1, "unit_price_pkr": "1450.5", "optional": False, "substitutes": []}]},
         "ok": True, "message": "Accepted", "at": "2026-12-18T10:45:07"},
        {"tool": "confirm_order", "args": {"quoted_total_pkr": "1750", "delivery_minutes": 45, "restaurant_items": [["karahi", 1]]}, "ok": False,
         "message": "Refused", "at": "2026-12-18T10:45:47"},
        {"tool": "end", "args": {"outcome": "ordered", "reason": "done"}, "ok": True, "message": "", "at": "2026-12-18T10:46:00"},
    ],
    "transcript": [
        {"role": "restaurant", "text": "Hello", "at": "2026-12-18T10:44:30"},
        {"role": "agent", "text": "Hi", "at": "2026-12-18T10:44:35"},
        {"role": "restaurant", "text": "1,750", "at": "2026-12-18T10:45:45"},
    ],
    "started_at": "2026-12-18T15:44:24", "ended_at": "2026-12-18T10:46:10",
}
INPUTS = {"job_id": "restaurant_order", "choice_id": "bundu_khan", "fields": {}}


def run(report=REPORT, **changes):
    options = {"call_id": "20261218-154424", "timezone": "Asia/Karachi", "agent_inputs": INPUTS, "agent_version": "abc"}
    return export(report, **{**options, **changes})


def test_both_clocks_become_one_and_events_are_in_order():
    call = run()
    assert call["started_at"] == "2026-12-18T15:44:24+05:00"
    assert call["ended_at"] == "2026-12-18T10:46:10+00:00"
    assert [e["seq"] for e in call["events"]] == list(range(1, len(call["events"]) + 1))
    assert call["events"][0] == {"type": "turn", "seq": 1, "offset_ms": 6000, "speaker": "caller", "text": "Hello"}
    kinds = [e.get("name") or e.get("speaker") or e["type"] for e in call["events"]]
    assert kinds == ["caller", "agent", "set_fees", "tool_result", "plan_order", "tool_result", "caller", "confirm_order", "tool_result"]


def test_arguments_are_what_the_model_sent():
    tools = {e["name"]: e["arguments"] for e in run()["events"] if e["type"] == "tool_call"}
    assert tools["set_fees"] == {"delivery_fee_pkr": 150}  # the report adds corrected=False when the model left it out
    assert tools["plan_order"]["items"][0]["unit_price_pkr"] == 1450.5
    assert tools["confirm_order"] == {"quoted_total_pkr": 1750, "delivery_minutes": 45, "restaurant_items": [{"name": "karahi", "quantity": 1}]}


def test_a_correction_the_model_did_claim_is_kept():
    event = {**REPORT["tool_events"][0], "args": {"tax_pkr": "150", "corrected": True}}
    tools = [e for e in run({**REPORT, "tool_events": [event]})["events"] if e["type"] == "tool_call"]
    assert tools[0]["arguments"] == {"tax_pkr": 150, "corrected": True}


def test_results_are_what_the_model_read():
    result = next(e for e in run()["events"] if e["type"] == "tool_result")
    assert json.loads(result["content"]) == {"ok": True, "message": "Recorded"}


def test_what_is_missing_is_said():
    call = run()
    assert any("cut off" in gap for gap in call["gaps"])
    assert any("supplied" in gap for gap in call["gaps"])
    assert any("corrected" in gap for gap in call["gaps"])
    assert call["source"]["agent_version"] == "abc"


def test_a_clock_that_cannot_be_right_is_refused():
    with pytest.raises(ExportError, match="timezone"):
        run(timezone="UTC")  # the first event would come five hours before the start
    with pytest.raises(ExportError, match="at"):
        run({**REPORT, "transcript": [{"role": "agent", "text": "x"}]})


def test_the_command_writes_the_file(tmp_path):
    report = tmp_path / "20261218-154424.json"
    report.write_text(json.dumps(REPORT), encoding="utf-8")
    out = tmp_path / "call.json"
    main([str(report), "--choice", "bundu_khan", "--timezone", "Asia/Karachi", "--agent-version", "abc", "-o", str(out)])
    call = json.loads(out.read_text(encoding="utf-8"))
    assert call["call_id"] == "20261218-154424"
    assert call["agent_inputs"]["fields"]["budget_pkr"] == "3000"  # the page's own default for this restaurant
