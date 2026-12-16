"""Final review of the natural-conversation branch (2026-12-06): the findings fixed, one test each."""

from datetime import datetime
from decimal import Decimal as D

import pytest

from order_agent.jobs.restaurant_order.call import CallController
from order_agent.model.rules import OrderSession, none_said_in

NOW = datetime(2026, 11, 23, 19, 30)
DETAILS = "Deliver to House 12, Street 4, F-7/2, Islamabad; my number is 0300-0000000."


def _session(brief, biryani=D("300"), fee=D("100")):
    s = OrderSession(brief, NOW, listen=True)
    s.hear(f"Chicken biryani is {biryani} rupees each, raita is 50, delivery is {fee}, no tax, no minimum order.")
    s.hear("It'll be 900 rupees, about 30 minutes.")
    assert s.add_item("chicken biryani", 2, biryani).ok
    assert s.add_item("raita", 1, D("50")).ok
    assert s.set_fees(fee, D("0")).ok
    assert s.set_minimum_order(D("0")).ok
    s.agent_said(DETAILS)
    return s


def test_agreeing_without_repeating_the_number_confirms_the_codes_total(brief):
    """Important 1: "Yes, that's right" after "I make it 750 ..." was refused as "has not said 750"."""
    s = _session(brief)
    s.confirm_order(D("900"), 30)
    s.hear("Yes, that's right, sorry.")
    assert s.confirm_order(D("750"), 30).ok


def test_insisting_on_another_total_does_not_let_the_codes_total_through(brief):
    s = _session(brief)
    s.confirm_order(D("900"), 30)
    s.hear("No, it is 900.")
    assert not s.confirm_order(D("750"), 30).ok


@pytest.mark.parametrize("line", [
    "No, there's a minimum order and it's 1000.",
    "No, there is a delivery fee and it is 150.",
    "No sorry, there is tax and it is 50",
])
def test_an_amount_after_and_it_is_still_belongs_to_the_fee(line):
    """Important 2: "and it's 1000" links the amount back; it is not a new part of the sentence."""
    assert none_said_in(line) == set()


def test_a_filler_dropped_in_one_turn_does_not_swallow_the_next_turns_reply(brief, tmp_path):
    """Minor 3, re-graded: the bot would have said nothing to "Please hold a moment"."""
    c = CallController(brief, reports_dir=tmp_path, now=NOW)
    c.restaurant_spoke("Biryani is 300 each.")
    assert c.acknowledgement(["add_item"]) == "Okay."
    assert c.after_acknowledgement("Okay.") == ""
    c.restaurant_spoke("Please hold a moment.")
    assert c.after_acknowledgement("Sure.") == "Sure."


def test_the_wrong_total_refusal_allows_a_corrected_fee(brief):
    """Minor 4, re-graded: "Sorry, delivery is 250 now, so 900" is a real correction (spec 002 acceptance 2)."""
    s = _session(brief)
    message = s.confirm_order(D("900"), 30).message
    assert "or a fee, record it with set_fees and corrected=true" in message


def test_fewer_charged_is_not_said_with_only(brief):
    """Minor 5, re-graded: they charged for one biryani; "I only want two" is the wrong word."""
    s = _session(brief)
    s.hear("Sorry, 450.")
    message = s.confirm_order(D("450"), 30).message  # 450 = one biryani at 300 + raita 50 + delivery 100
    spoken = message.split('Say exactly: "')[1].split('"')[0]
    assert spoken.endswith("Could you check? I want two chicken biryani.") and "only" not in spoken


def test_whole_amounts_from_float_arguments_are_said_without_a_decimal(brief):
    """Minor 7, re-graded: Gemini sends 300.0; the line said "I make it 750.0: ... at 300.0"."""
    s = _session(brief, biryani=D("300.0"), fee=D("100.0"))
    assert '"I make it 750: two chicken biryani at 300, raita 50 and delivery 100. Could you check?' in s.confirm_order(D("900"), 30).message
