"""The Job interface (spec 011, data-model.md "Job", "Opening", "OnceLine", "ToolOutcome")."""
import dataclasses

import pytest

from order_agent.controller.job import Job, OnceLine, Opening
from order_agent.controller.tools import ToolOutcome

# Every member of the data-model.md Job table.
JOB_MEMBERS = (
    "job_id", "role", "opening", "instructions", "tool_specs", "dispatch", "nudge_text", "heard", "said",
    "spoken_text", "once_lines", "acknowledgement", "after_acknowledgement", "stt_hint", "build_report",
    "dropped_reason", "unavailable_line", "result_message",
)


def test_job_protocol_declares_members():
    declared = set(dir(Job)) | set(getattr(Job, "__annotations__", {}))
    missing = [m for m in JOB_MEMBERS if m not in declared]
    assert missing == []


def test_opening_and_once_line_are_frozen():
    opening = Opening(3.0, "Open the call.")
    assert (opening.wait_secs, opening.text) == (3.0, "Open the call.")
    line = OnceLine("Thank you, goodbye.", None)
    assert (line.text, line.on_said) == ("Thank you, goodbye.", None)
    with pytest.raises(dataclasses.FrozenInstanceError):
        opening.text = "x"
    with pytest.raises(dataclasses.FrozenInstanceError):
        line.text = "x"


def test_tool_outcome_end_defaults_to_none():
    assert ToolOutcome(ok=True, message="done").end is None
    assert ToolOutcome(ok=True, message="bye", run_llm=False, ended=True, end=("answered", "caller said goodbye")).end == (
        "answered", "caller said goodbye")


def test_tool_outcome_payload_unchanged_by_end():
    plain = ToolOutcome(ok=True, message="bye", run_llm=False, ended=True)
    ending = dataclasses.replace(plain, end=("ordered", "done"))
    assert ending.as_payload() == plain.as_payload() == {"ok": True, "message": "bye"}
