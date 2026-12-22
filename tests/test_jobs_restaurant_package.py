"""The restaurant tool layer lives in jobs/restaurant_order; the controller keeps only generic modules (spec 011, T007)."""
import importlib

import pytest


def test_restaurant_modules_live_in_jobs():
    from order_agent.jobs.restaurant_order.acknowledge import Acknowledger, worth_acknowledging
    from order_agent.jobs.restaurant_order.dispatcher import ToolDispatcher
    from order_agent.jobs.restaurant_order.prompt import build_system_prompt
    from order_agent.jobs.restaurant_order.toolspecs import PLAN_ORDER_SPEC, TOOL_SPECS

    assert all(callable(x) for x in (Acknowledger, worth_acknowledging, ToolDispatcher, build_system_prompt))
    assert PLAN_ORDER_SPEC.name == "plan_order" and [s.name for s in TOOL_SPECS][-1] == "end_call"


def test_controller_keeps_only_generic_modules():
    toolspecs = importlib.import_module("order_agent.controller.toolspecs")
    tools = importlib.import_module("order_agent.controller.tools")
    assert hasattr(toolspecs, "ToolSpec") and not hasattr(toolspecs, "TOOL_SPECS")
    assert not hasattr(toolspecs, "PLAN_ORDER_SPEC")
    assert hasattr(tools, "ToolOutcome") and not hasattr(tools, "ToolDispatcher")
    for gone in ("order_agent.controller.prompt", "order_agent.controller.acknowledge"):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(gone)
