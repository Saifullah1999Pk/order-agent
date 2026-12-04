"""Spec 005 follow-up: in a call, "none" (0) for the delivery fee, tax or minimum must be something the restaurant said.

Why: run 20261130-121742 (minimum_reachable). The bot asked about the minimum, the simulated restaurant ignored the
question, and the bot recorded set_minimum_order(0) ("no minimum") anyway, then ordered Rs 1950 of food against a
Rs 2200 minimum. Spec 004 left zero unchecked; this closes that gap.
"""

from datetime import datetime
from decimal import Decimal

import pytest

from order_agent.model.rules import OrderSession

NOW = datetime(2026, 11, 23, 19, 30)
D = Decimal


@pytest.fixture
def s(brief):
    return OrderSession(brief, NOW, listen=True)


def test_replay_121742_unanswered_minimum_cannot_be_none(s):
    s.hear("We have two chicken biryanis and one raita ready for you. The subtotal is Rs 1950, and the delivery fee is Rs 150, making the total Rs 2100. We don't charge tax.")
    r = s.set_minimum_order(D("0"))
    assert not r.ok
    assert "has not said there is no minimum order" in r.message
    assert s.set_fees(D("150"), D("0")).ok  # "We don't charge tax" grounds tax 0


@pytest.mark.parametrize("line", [
    "There is no tax, and there is no minimum order.",
    "No, there is no delivery fee, tax, or minimum order.",
    "There is no tax or minimum order required.",
    "We don't have a minimum order.",
])
def test_said_no_minimum(s, line):
    s.hear(line)
    assert s.set_minimum_order(D("0")).ok


@pytest.mark.parametrize("line", [
    "No, there is no delivery fee, tax, or minimum order.",
    "Delivery is free today.",
    "We offer free delivery.",
])
def test_said_no_delivery_fee(s, line):
    s.hear(line)
    assert s.set_fees(D("0"), None).ok


@pytest.mark.parametrize("line", [
    "The total is Rs 2450, including delivery.",
    "The total for two chicken biryani and one raita is Rs 2700, including delivery.",
    "Your order will be Rs 2750, which includes the delivery fee.",
])
def test_including_delivery_is_not_no_fee(s, line):
    s.hear(line)
    r = s.set_fees(D("0"), None)
    assert not r.ok and "has not said there is no delivery fee" in r.message


@pytest.mark.parametrize("line", ["There is no tax.", "We don't charge tax.", "No tax and no minimum order."])
def test_said_no_tax(s, line):
    s.hear(line)
    assert s.set_fees(None, D("0")).ok


def test_stated_minimum_is_not_none(s):
    s.hear("Our minimum order is Rs 2200 on the food, not including the delivery fee.")
    assert not s.set_minimum_order(D("0")).ok


def test_bare_session_accepts_zero(brief):
    bare = OrderSession(brief, NOW)
    assert bare.set_minimum_order(D("0")).ok and bare.set_fees(D("0"), D("0")).ok


# A bare "no" answers what the agent just asked (terse_staff run 20261130-153555: the staff answered "no." to the
# fee/tax/minimum question; requiring "no tax" spelled out left the bot asking until max turns). As before (spec 002,
# FR-011/014), a bare "no" to a combined question does not tell the delivery fee.


def test_bare_no_to_a_tax_question_means_no_tax(s):
    s.agent_said("Is there any tax?")
    s.hear("no.")
    assert s.set_fees(None, D("0")).ok


def test_bare_no_to_a_fee_question_means_no_fee(s):
    s.agent_said("Is there a delivery fee?")
    s.hear("No.")
    assert s.set_fees(D("0"), None).ok


def test_bare_no_to_the_combined_question_covers_tax_and_minimum_not_the_fee(s):
    s.agent_said("Could you let me know the delivery fee, any tax, and if there is a minimum order?")
    s.hear("no")
    assert s.set_fees(None, D("0")).ok
    assert s.set_minimum_order(D("0")).ok
    r = s.set_fees(D("0"), None)
    assert not r.ok and "has not said there is no delivery fee" in r.message


def test_bare_no_without_a_question_counts_for_nothing(s):
    s.hear("no.")
    assert not s.set_fees(None, D("0")).ok


def test_bare_no_to_an_unrelated_question_counts_for_nothing(s):
    s.agent_said("Is there any tax?")
    s.hear("Sure.")  # the restaurant's next line answers something else first
    s.agent_said("Do you have raita?")
    s.hear("no.")
    assert not s.set_fees(None, D("0")).ok


def test_a_no_with_an_amount_is_not_a_bare_no(s):
    s.agent_said("Is there a delivery fee?")
    s.hear("No, the delivery fee is Rs 150.")
    assert not s.set_fees(D("0"), None).ok
    assert s.set_fees(D("150"), None).ok


# Scored run 8 (20261204-144942) terse_staff: "Is there a delivery fee, and how much is it?" got "no. 45 minutes."; the
# delivery time after the "no" made it not count, so the bot asked about the fee again and was failed for repeating.


def test_a_no_followed_only_by_a_delivery_time_is_still_a_bare_no(s):
    s.agent_said("Is there a delivery fee, and how much is it?")
    s.hear("no. 45 minutes.")
    assert s.set_fees(D("0"), None).ok


def test_a_no_followed_by_an_amount_that_is_not_a_time_is_not_a_bare_no(s):
    s.agent_said("Is there a delivery fee, and how much is it?")
    s.hear("no. 150.")
    assert not s.set_fees(D("0"), None).ok
