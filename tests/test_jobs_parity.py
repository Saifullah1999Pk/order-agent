"""Characterization of today's restaurant-call texts (spec 011, T002).

Every text the restaurant call shows the LLM or says aloud is pinned byte-for-byte in
tests/data/parity/restaurant_job_snapshot.json, generated from the unchanged code. The test passes on
today's code and must stay green through the whole split into core and job: later tasks change only
where it imports from (reason "module moved"), never the snapshot.

Regenerate only on purpose: ``uv run python tests/test_jobs_parity.py --write``.
"""
import json
import sys
from datetime import datetime
from pathlib import Path

from order_agent.controller.nudge import MENU_NUDGE_TEXT, NUDGE_TEXT
from order_agent.controller.prompt import build_system_prompt
from order_agent.controller.session import OPENING_TEXT
from order_agent.controller.toolspecs import PLAN_ORDER_SPEC, TOOL_SPECS
from order_agent.heads.voice.fast_stt import stt_hint
from order_agent.model.brief import load_brief
from order_agent.model.restaurant import brief_from_restaurant, load_restaurant
from order_agent.model.rules import MISMATCH_GOODBYE, NO_PRICES_GOODBYE, ORDER_GOODBYE, OVER_BUDGET_GOODBYE

ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT = ROOT / "tests" / "data" / "parity" / "restaurant_job_snapshot.json"
FIXED_NOW = datetime(2026, 12, 10, 19, 30)


def _spec(spec) -> dict:
    return {"name": spec.name, "description": spec.description, "properties": spec.properties,
            "required": list(spec.required)}


def build_snapshot() -> dict:
    briefs = {}
    for path in sorted((ROOT / "briefs").glob("*.yaml")):
        brief = load_brief(path)
        briefs[f"briefs/{path.name}"] = {"system_prompt": build_system_prompt(brief), "stt_hint": stt_hint(brief)}
    restaurants = {}
    for path in sorted((ROOT / "restaurants").glob("*.yaml")):
        restaurant = load_restaurant(path)
        brief = brief_from_restaurant(restaurant, restaurant.goal, FIXED_NOW)
        assert brief.menu_mode
        restaurants[f"restaurants/{path.name}"] = {
            "system_prompt": build_system_prompt(brief),
            "stt_hint": stt_hint(brief, restaurant.item_names()),
        }
    return {
        "briefs": briefs,
        "restaurants": restaurants,
        "tool_specs": [_spec(s) for s in TOOL_SPECS],
        "plan_order_spec": _spec(PLAN_ORDER_SPEC),
        "opening_text": OPENING_TEXT,
        "nudge_text": NUDGE_TEXT,
        "menu_nudge_text": MENU_NUDGE_TEXT,
        "goodbyes": {
            "over_budget": OVER_BUDGET_GOODBYE,
            "no_prices": NO_PRICES_GOODBYE,
            "mismatch": MISMATCH_GOODBYE,
            "order": ORDER_GOODBYE,
        },
    }


def _canonical(data: dict) -> dict:
    return json.loads(json.dumps(data))  # tuples to lists, as the file stores them


def test_restaurant_texts_byte_identical_to_snapshot():
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    actual = _canonical(build_snapshot())
    assert actual.keys() == expected.keys()
    for key in expected:
        assert actual[key] == expected[key], key


if __name__ == "__main__":
    if "--write" not in sys.argv:
        raise SystemExit("pass --write to regenerate the snapshot")
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(json.dumps(build_snapshot(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
