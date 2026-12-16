"""Spec 005: the fee, tax and minimum order must be known before confirm_order; set_minimum_order(0) = none."""

from datetime import datetime
from decimal import Decimal

import pytest

from order_agent.jobs.restaurant_order.toolspecs import TOOL_SPECS
from order_agent.model.rules import OrderSession

NOW = datetime(2026, 11, 23, 19, 30)
D = Decimal


@pytest.fixture
def s(brief):
    s = OrderSession(brief, NOW, listen=True)  # a live-call rule, on when the controller listens
    s.hear("Delivery fee is Rs 150, no tax, no minimum order. That's Rs 2100 in total. Delivery takes 45 minutes.")
    return s


def test_rule_is_off_for_a_bare_session(brief):
    bare = OrderSession(brief, NOW)
    assert bare.add_item("chicken biryani", 2).ok
    assert bare.confirm_order(D("2100"), 45).ok


def _cart(s):
    assert s.add_item("chicken biryani", 2).ok


def test_confirm_refused_until_fee_tax_and_minimum_known(s):
    """Replay of 20261128-235738 minimum_reachable attempt 1: confirmed Rs 2100 having asked nothing."""
    _cart(s)
    r = s.confirm_order(D("2100"), 45, [("chicken biryani", 2)])
    assert not r.ok
    assert "delivery fee, tax and minimum order" in r.message
    assert "in one question" in r.message
    assert s.state == "open"


def test_refusal_names_only_what_is_missing(s):
    _cart(s)
    assert s.set_fees(D("150"), D("0")).ok
    r = s.confirm_order(D("2100"), 45)
    assert not r.ok
    assert "minimum order" in r.message and "delivery fee" not in r.message.split("Refused:")[1].split(".")[0]


def test_confirm_ok_once_all_known(s):
    _cart(s)
    assert s.set_fees(D("150"), D("0")).ok
    assert s.set_minimum_order(D("0")).ok
    s.agent_said("Deliver to House 12, Street 4, F-7/2, Islamabad; my number is 0300-0000000.")  # spec 006: the agent gave its address and number
    assert s.confirm_order(D("2100"), 45, [("chicken biryani", 2)]).ok


def test_set_minimum_zero_means_none(s):
    r = s.set_minimum_order(D("0"))
    assert r.ok
    assert "no minimum order" in r.message.lower()
    assert s.minimum_order_pkr is None


def test_zero_after_a_stated_minimum_is_refused(s):
    s.hear("Our minimum order is Rs 2200. Delivery takes 45 minutes.")
    assert s.set_minimum_order(D("2200")).ok
    r = s.set_minimum_order(D("0"))
    assert not r.ok
    assert "already said the minimum order is 2200" in r.message
    assert s.minimum_order_pkr == D("2200")


def test_negative_minimum_still_refused(s):
    assert not s.set_minimum_order(D("-1")).ok


def test_minimum_is_grounded_when_listening(brief):
    s = OrderSession(brief, NOW, listen=True)
    r = s.set_minimum_order(D("2200"))
    assert not r.ok and "has not said 2200" in r.message
    s.hear("Our minimum order is Rs 2200 on the food. Delivery takes 45 minutes.")
    assert s.set_minimum_order(D("2200")).ok
    assert s.set_minimum_order(D("0")).ok is False  # a stated minimum cannot become none


def test_tool_text_says_zero_only_when_none():
    spec = next(t for t in TOOL_SPECS if t.name == "set_minimum_order")
    assert "Use 0 only if the restaurant clearly said there is no minimum" in spec.properties["minimum_pkr"]["description"]


def test_prompt_says_record_no_minimum(brief):
    from order_agent.jobs.restaurant_order.prompt import build_system_prompt

    assert "record no minimum with set_minimum_order 0" in build_system_prompt(brief)


# Scored run 3 (20261202-160144) price_drop_optional: the restaurant ignored "is there any tax or minimum order?"
# five times; the bot could not confirm and ended not_ordered. After two unanswered asks (with the restaurant
# speaking in between), confirm_order goes ahead with the restaurant's total.


def _drop_optional(s):
    s.hear("We are currently offering chicken biryani at Rs 1150 each, raita at Rs 250, and a delivery fee of Rs 150. Delivery takes 45 minutes.")
    s.agent_said("I would like 2 chicken biryani, please. Is there any tax or minimum order?")
    assert s.add_item("chicken biryani", 2, Decimal("1150")).ok
    assert s.set_fees(Decimal("150"), None).ok
    s.agent_said("My delivery address is House 12, Street 4, F-7/2, Islamabad, and my callback number is 0300-0000000.")


def test_tax_and_minimum_asked_once_still_block_confirming(brief):
    s = OrderSession(brief, NOW, listen=True)
    _drop_optional(s)
    s.hear("We have 2 chicken biryani for Rs 2450, which includes the delivery fee. Would you like to add anything else?")
    r = s.confirm_order(Decimal("2450"), 45)
    assert not r.ok and "tax and minimum order" in r.message


def test_after_two_unanswered_asks_the_restaurants_total_is_enough(brief):
    s = OrderSession(brief, NOW, listen=True)
    _drop_optional(s)
    s.hear("We have 2 chicken biryani for Rs 2450, which includes the delivery fee. Would you like to add anything else?")
    s.agent_said("Is there any tax or minimum order?")
    s.hear("We have 2 chicken biryani for Rs 2450, which includes the delivery fee. Would you like to add anything else?")
    r = s.confirm_order(Decimal("2450"), 45)
    assert r.ok, r.message


def test_two_asks_in_the_same_turn_count_once(brief):
    s = OrderSession(brief, NOW, listen=True)
    _drop_optional(s)
    s.agent_said("Sorry, is there any tax or minimum order?")  # no restaurant line in between
    s.hear("We have 2 chicken biryani for Rs 2450.")
    assert not s.confirm_order(Decimal("2450"), 45).ok


def test_a_delivery_fee_asked_twice_with_only_bare_nos_lets_the_total_stand(brief):
    """Scored run 3 terse_staff: "no." to every combined fee question; the restaurant's total 2100 is binding."""
    s = OrderSession(brief, NOW, listen=True)
    s.agent_said("I'd like to order two chicken biryani and one raita for delivery, please.")
    s.hear("2 chicken biryani + 1 raita = 2100. 45 minutes.")
    assert s.add_item("chicken biryani", 2).ok
    assert s.add_item("raita", 1).ok
    s.agent_said("Could you please let me know if there are any delivery fees or taxes, and if you have a minimum order requirement?")
    s.hear("no.")
    assert s.set_minimum_order(Decimal("0")).ok
    s.agent_said("My delivery address is House 12, Street 4, F-7/2, Islamabad, and my callback number is 0300-0000000. Is there any delivery fee or tax?")
    s.hear("no.")
    r = s.confirm_order(Decimal("2100"), 45)
    assert r.ok, r.message


def test_the_fee_refusal_gives_the_exact_question_to_ask(brief):
    s = OrderSession(brief, NOW, listen=True)
    s.hear("2 chicken biryani = 1950. 45 minutes.")
    assert s.add_item("chicken biryani", 2).ok
    s.agent_said("Deliver to House 12, Street 4, F-7/2, Islamabad; my number is 0300-0000000.")
    r = s.confirm_order(Decimal("1950"), 45)
    assert not r.ok and "Is there a delivery fee, and how much is it?" in r.message


# Sweep 20261203-155634 late_delivery: set_fees(fee 0, tax 0) was refused as a whole because "includes the delivery
# fee" is not "no fee", so the "no tax" the restaurant really said was lost and the bot asked about tax again.


def test_the_part_the_restaurant_said_is_recorded_when_the_other_part_is_refused(brief):
    s = OrderSession(brief, NOW, listen=True)
    s.hear("The total for two chicken biryani and one raita is Rs 2100, which includes the delivery fee. There is no tax or minimum order.")
    r = s.set_fees(Decimal("0"), Decimal("0"))
    assert not r.ok
    assert "Recorded: tax 0 PKR" in r.message and "has not said there is no delivery fee" in r.message
    assert s.set_minimum_order(Decimal("0")).ok
    s.hear("The delivery fee is Rs 150, which is already included in the total.")
    assert s.set_fees(Decimal("150"), None).ok
    assert s.tax_pkr == 0 and s.delivery_fee_pkr == 150


def test_both_parts_unsaid_records_nothing(brief):
    s = OrderSession(brief, NOW, listen=True)
    s.hear("The total is Rs 2100.")
    r = s.set_fees(Decimal("0"), Decimal("0"))
    assert not r.ok and "Recorded" not in r.message
