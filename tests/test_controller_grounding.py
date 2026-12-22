"""Spec 004 T3: the controller turns listening on and feeds the restaurant's lines (never the agent's)."""

from datetime import datetime

from order_agent.jobs.restaurant_order.call import CallController

NOW = datetime(2026, 11, 23, 19, 30)


def _c(brief, tmp_path):
    return CallController(brief, reports_dir=tmp_path, now=NOW)


def test_controller_turns_listening_on(brief, tmp_path):
    assert _c(brief, tmp_path).session.listening


async def test_restaurant_line_grounds_a_price(brief, tmp_path):
    c = _c(brief, tmp_path)
    c.add_line("restaurant", "biryani is Rs 1150 each")
    outcome = await c.perform("add_item", {"name": "chicken biryani", "quantity": 2, "unit_price_pkr": 1150})
    assert outcome.ok, outcome.message


async def test_restaurant_spoke_with_text_grounds(brief, tmp_path):
    c = _c(brief, tmp_path)
    c.restaurant_spoke("raita is Rs 250")
    outcome = await c.perform("add_item", {"name": "raita", "quantity": 1, "unit_price_pkr": 250})
    assert outcome.ok, outcome.message


async def test_agent_line_does_not_ground(brief, tmp_path):
    c = _c(brief, tmp_path)
    c.add_line("agent", "is it Rs 1375 each?")
    outcome = await c.perform("add_item", {"name": "chicken biryani", "quantity": 2, "unit_price_pkr": 1375})
    assert not outcome.ok
    assert "has not said 1375" in outcome.message
