"""The brief's optional item is asked for, not left out (scored run 9, 20261205-130732).

3 of 11 calls never asked for the optional raita although it fitted the budget, and in sold_out_substitute the bot
turned it down when the restaurant offered it ("No thank you, I'll pass on the raita", Rs 2500 = the budget). Since
2026-12-02 about 30% of calls left it out of the first order. "Optional" means "drop it only if it does not fit",
so the tool result for a required item reminds the bot to ask for it, until it has been tried.
"""

from datetime import datetime
from decimal import Decimal as D

from order_agent.jobs.restaurant_order.prompt import build_system_prompt
from order_agent.model.rules import OrderSession

NOW = datetime(2026, 11, 23, 19, 30)


def _session(brief):
    s = OrderSession(brief, NOW, listen=True)
    s.agent_said("I'd like two chicken biryani for delivery, please.")
    s.hear("Chicken biryani is Rs 900 each. Delivery fee 150, no tax, no minimum.")
    return s


def test_adding_the_required_item_reminds_the_bot_to_ask_for_the_optional_one(brief):
    r = _session(brief).add_item("chicken biryani", 2, D("900"))
    assert r.ok and "1 x raita" in r.message and "ask for it too" in r.message


def test_no_reminder_once_the_optional_item_is_in_the_cart(brief):
    s = _session(brief)
    s.agent_said("And one raita, please. How much is it?")
    s.hear("Raita is 150.")
    assert s.add_item("raita", 1, D("150")).ok
    assert "ask for it too" not in s.add_item("chicken biryani", 2, D("900")).message


def test_no_reminder_once_the_optional_item_was_refused_as_over_budget(brief):
    s = OrderSession(brief, NOW, listen=True)
    s.agent_said("I'd like two chicken biryani and one raita. How much are they?")
    s.hear("Biryani is 900 each, raita is 1500. Delivery fee 150, no tax, no minimum.")
    assert s.set_fees(D("150"), D("0")).ok
    assert s.add_item("chicken biryani", 1, D("900")).ok
    assert not s.add_item("raita", 1, D("1500")).ok  # 900 + 150 + 1500 > 2500
    r = s.add_item("chicken biryani", 1, D("900"))
    assert r.ok and "ask for it too" not in r.message


def test_no_reminder_when_the_restaurant_said_it_is_not_available(brief):
    s = _session(brief)
    s.hear("Sorry, raita is finished today.")
    assert "ask for it too" not in s.add_item("chicken biryani", 2, D("900")).message


def test_adding_the_optional_item_itself_does_not_remind(brief):
    s = _session(brief)
    s.agent_said("And one raita, please.")
    assert "ask for it too" not in s.add_item("raita", 1).message


def test_the_prompt_says_to_ask_for_an_optional_item_and_drop_it_only_on_a_refusal(brief):
    prompt = build_system_prompt(brief)
    assert "1 x raita (optional: ask for it together with your other items; leave it out only if the restaurant does not have it or a tool says it does not fit the budget)" in prompt
