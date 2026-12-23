"""The approved voiceregress tests still fit the agent (spec 014, review I1), checked offline in the unit job.

voiceregress reports an agent that cannot be built, or lost a tool or argument a test checks, as "could not run", which
the voice job only warns about. Here a change that breaks either fails the unit tests instead.
"""

import importlib
from datetime import datetime
from pathlib import Path

import pytest
import yaml
from livekit.agents import llm

from order_agent.config import Settings
from order_agent.evaltools.voice_ci import approved_tests, missing_for
from order_agent.heads.livekit import replay_target

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def made_up_key(monkeypatch):
    monkeypatch.setattr(replay_target, "load_settings", lambda: Settings(google_api_key="not-a-key", model="m-1"))


def _target(root: Path):
    module, _, name = yaml.safe_load((root / "voiceregress.yaml").read_text(encoding="utf-8"))["target"].partition(":")
    return getattr(importlib.import_module(module), name)


def problems(root: Path) -> list[str]:
    """For each approved test: what it checks that the agent built for it does not have."""
    build, found = _target(root), []
    for path in approved_tests(root / "voice-tests"):
        test = yaml.safe_load(path.read_text(encoding="utf-8"))
        agent = build(test.get("agent_inputs") or {}, datetime.fromisoformat(str(test["started_at"])))
        described = llm.ToolContext(agent.tools).parse_function_tools("openai")
        tools = {d["function"]["name"]: set(d["function"]["parameters"].get("properties", {})) for d in described}
        found += [f"{path.name}: {m}" for m in missing_for(test, tools)]
    return found


def test_the_configured_target_builds_the_agent():
    assert callable(_target(ROOT))


def test_every_approved_test_fits_the_agent():
    assert problems(ROOT) == []


def test_a_test_for_a_tool_the_agent_lost_is_found(tmp_path):
    (tmp_path / "voiceregress.yaml").write_text((ROOT / "voiceregress.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "voice-tests").mkdir()
    (tmp_path / "voice-tests" / "t.yaml").write_text(yaml.safe_dump({
        "schema_version": 1, "mode": "transcript", "started_at": "2026-12-18T15:44:24+05:00",
        "agent_inputs": {"job_id": "restaurant_order", "choice_id": "bundu_khan",
                         "fields": {"what": "Dinner for 2", "budget_pkr": "3000", "deliver_by": "22:00"}},
        "expect": [{"check": "argument_said", "tool": "confirm_order", "argument": "delivery_minutes"},
                   {"check": "tool_called", "tool": "confirm_order", "arguments": {"tip_pkr": 50}},
                   {"check": "tool_not_called", "tool": "refund_order"}],
        "approval": {"by": "test", "at": "2026-12-23T10:00:00Z", "content_hash": "x"},
    }), encoding="utf-8")
    assert problems(tmp_path) == ["t.yaml: confirm_order has no argument tip_pkr",
                                  "t.yaml: the agent has no tool named refund_order"]
