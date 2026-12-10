import hashlib
import json
from dataclasses import asdict

from order_agent.controller.toolspecs import ToolSpec
from order_agent.jobs.restaurant_order.toolspecs import TOOL_SPECS
from order_agent.jobs.restaurant_order.call import CallController
from order_agent.heads.voice.tools import build_tools

NAMES = ["add_item", "set_price", "remove_item", "set_fees", "set_minimum_order", "confirm_order", "end_call"]


def test_names_are_unique_and_ordered():
    names = [spec.name for spec in TOOL_SPECS]
    assert names == NAMES
    assert len(set(names)) == len(names)


def test_specs_are_frozen_toolspecs():
    assert all(isinstance(spec, ToolSpec) for spec in TOOL_SPECS)


def test_specs_match_voice_function_schemas(brief, tmp_path):
    schemas = {t.name: t for t in build_tools(CallController(brief, reports_dir=tmp_path)).standard_tools}
    for spec in TOOL_SPECS:
        schema = schemas[spec.name]
        assert spec.description == schema.description
        assert spec.properties == schema.properties
        assert spec.required == schema.required


# sha256 of the LLM-visible tool text (was identical to main's tools.py 9c38b8f until feature 002 added confirm_order.restaurant_items).
# A deliberate change to a tool description or schema must update this hash on purpose.
TOOL_TEXT_SHA256 = "0ad08ff3bb3e222600659e1e47ce9368f679f230a31acf8ed7f2de7705db66de"  # spec 005: set_minimum_order says when to use 0


def test_tool_text_is_pinned():
    text = json.dumps([asdict(spec) for spec in TOOL_SPECS], sort_keys=True)
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == TOOL_TEXT_SHA256


def test_confirm_order_has_optional_restaurant_items_array():
    spec = next(s for s in TOOL_SPECS if s.name == "confirm_order")
    prop = spec.properties["restaurant_items"]
    assert prop["type"] == "array"
    assert prop["items"]["type"] == "object"
    assert prop["items"]["properties"] == {"name": {"type": "string"}, "quantity": {"type": "integer"}}
    assert prop["items"]["required"] == ["name", "quantity"]
    assert spec.required == ["quoted_total_pkr", "delivery_minutes"]


def _menu_brief(make_brief):
    from decimal import Decimal
    return make_brief(wanted=[], goal="BBQ dinner for two", restaurant="Bundu Khan", budget_pkr=Decimal("3000"))


def test_plan_spec_only_in_menu_mode(brief, make_brief, tmp_path):
    from order_agent.jobs.restaurant_order.toolspecs import PLAN_ORDER_SPEC

    fixed = CallController(brief, reports_dir=tmp_path)
    assert fixed.tool_specs() == TOOL_SPECS
    assert "plan_order" not in [t.name for t in build_tools(fixed).standard_tools]

    menu = CallController(_menu_brief(make_brief), reports_dir=tmp_path)
    assert menu.tool_specs() == TOOL_SPECS + (PLAN_ORDER_SPEC,)
    schemas = {t.name: t for t in build_tools(menu).standard_tools}
    assert schemas["plan_order"].properties == PLAN_ORDER_SPEC.properties
    assert PLAN_ORDER_SPEC.name == "plan_order" and PLAN_ORDER_SPEC.required == ["items"]
    entry = PLAN_ORDER_SPEC.properties["items"]["items"]
    assert entry["required"] == ["name", "quantity"]
    assert set(entry["properties"]) == {"name", "quantity", "unit_price_pkr", "optional", "substitutes"}
    assert entry["properties"]["substitutes"] == {"type": "array", "items": {"type": "string"},
                                                  "description": entry["properties"]["substitutes"]["description"]}
