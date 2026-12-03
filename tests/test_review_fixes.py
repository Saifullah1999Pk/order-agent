"""Fixes from the branch review of 2026-12-01 (each finding was checked against the code before fixing).

1. The closing line said before confirm_order must not be swallowed after it (the call would hang, then drop).
2. After a quantity/fee hint, the next mismatch asks to itemise; only the one after that gives the goodbye.
3. A bare "no" answers an "is there any ...?" question, not "does the total include the delivery fee?".
4. "No, the delivery fee is one hundred and fifty rupees" is not "no delivery fee".
5. The confirm result works for the HTTP head too: say the line, then call end_call.
8. The give-up refusal names a too-late delivery as a reason to end.
"""

import asyncio
from datetime import datetime
from decimal import Decimal

from order_agent.controller.speech import SpokenTextGuard
from order_agent.model.rules import MISMATCH_GOODBYE, ORDER_GOODBYE, TOTAL_MISMATCH, OrderSession, none_said_in

NOW = datetime(2026, 11, 23, 19, 30)
D = Decimal
DETAILS = "Deliver to House 12, Street 4, F-7/2, Islamabad; my number is 0300-0000000."
FIRST, SECOND = "Yes, please go ahead with the order.", "Thank you, goodbye."


def _say(guard, text):
    return asyncio.run(guard(text, "sentence"))


# 1 ---------------------------------------------------------------------------------------------------


def test_a_closing_line_ignored_before_confirm_is_spoken_and_reported_after_it():
    acted = {"now": False}
    calls = []

    def on_order():
        calls.append(acted["now"])
        return acted["now"]  # the controller ignores it until the order is confirmed

    guard = SpokenTextGuard(on_order_goodbye=on_order)
    _say(guard, FIRST)
    _say(guard, SECOND)
    assert calls == [False]
    acted["now"] = True  # confirm_order succeeded
    assert _say(guard, FIRST) == FIRST  # not swallowed as a repeat
    assert _say(guard, SECOND) == SECOND
    assert calls == [False, True]
    assert _say(guard, FIRST) == ""  # once acted on, a repeat is dropped
    assert calls == [False, True]


def test_callbacks_that_return_nothing_still_count_as_acted_on():
    calls = []
    guard = SpokenTextGuard(on_goodbye=lambda: calls.append("x"))
    _say(guard, "I'm sorry, that is over my budget, so I won't order today.")
    _say(guard, SECOND)
    _say(guard, "I'm sorry, that is over my budget, so I won't order today.")
    _say(guard, SECOND)
    assert calls == ["x"]


# 2 ---------------------------------------------------------------------------------------------------


def _priced(s):
    s.hear("Biryani Rs 900 each, raita Rs 150, delivery fee Rs 150, no tax, no minimum order. Total Rs 2250. Delivery takes 45 minutes.")
    assert s.add_item("chicken biryani", 2, D("900")).ok
    assert s.add_item("raita", 1, D("150")).ok
    assert s.set_fees(D("150"), D("0")).ok
    assert s.set_minimum_order(D("0")).ok
    s.agent_said(DETAILS)


def test_after_a_hint_the_next_mismatch_asks_to_itemise_then_the_goodbye():
    s = OrderSession(_brief(), NOW, listen=True)
    _priced(s)
    first = s.confirm_order(D("2250"), 45)
    assert "delivery fee twice" in first.message
    assert s.confirm_order(D("2250"), 45).message == first.message  # same turn: same hint
    s.hear("Okay, 2250 then.")
    assert s.confirm_order(D("2250"), 45).message == TOTAL_MISMATCH
    s.hear("Biryani 1800, raita 150, delivery 150, so 2250.")
    assert MISMATCH_GOODBYE in s.confirm_order(D("2250"), 45).message


# 3 ---------------------------------------------------------------------------------------------------


def test_a_bare_no_to_an_includes_question_is_not_a_none():
    s = OrderSession(_brief(), NOW, listen=True)
    s.agent_said("Does that total include the delivery fee?")
    s.hear("No.")
    r = s.set_fees(D("0"), None)
    assert not r.ok and "has not said there is no delivery fee" in r.message


def test_a_bare_no_to_a_question_with_an_amount_is_not_a_none():
    s = OrderSession(_brief(), NOW, listen=True)
    s.agent_said("The delivery fee is 150, right?")
    s.hear("No.")
    assert not s.set_fees(D("0"), None).ok


def test_a_bare_no_to_an_is_there_question_is_still_a_none():
    s = OrderSession(_brief(), NOW, listen=True)
    s.agent_said("Is there a delivery fee?")
    s.hear("No.")
    assert s.set_fees(D("0"), None).ok


# 4 ---------------------------------------------------------------------------------------------------


def test_an_amount_in_words_after_no_is_not_a_none():
    assert none_said_in("No, the delivery fee is one hundred and fifty rupees.") == set()
    assert none_said_in("No, the tax is two hundred.") == set()


def test_a_none_followed_by_another_clause_with_an_amount_is_still_a_none():
    assert none_said_in("No delivery fee, and the total is 2100.") == {"delivery fee"}


def test_hear_uses_the_same_reading():
    s = OrderSession(_brief(), NOW, listen=True)
    s.hear("No, the delivery fee is one hundred and fifty rupees.")
    assert not s.set_fees(D("0"), None).ok
    assert s.set_fees(D("150"), None).ok


# 5 and 8 -----------------------------------------------------------------------------------------------


def test_the_confirm_result_says_to_call_end_call_after_the_line():
    s = OrderSession(_brief(), NOW, listen=True)
    s.hear("Biryani Rs 900 each, delivery Rs 150, no tax, no minimum order, total Rs 1950. Delivery takes 45 minutes.")
    assert s.add_item("chicken biryani", 2, D("900")).ok
    assert s.set_fees(D("150"), D("0")).ok
    assert s.set_minimum_order(D("0")).ok
    s.agent_said(DETAILS)
    r = s.confirm_order(D("1950"), 45)
    assert f'say exactly "{ORDER_GOODBYE}"' in r.message and 'then call end_call with outcome "ordered"' in r.message
    assert "ends by itself" not in r.message


def test_the_give_up_refusal_names_a_late_delivery_as_a_reason():
    s = OrderSession(_brief(), NOW, listen=True)
    s.hear("Chicken biryani is Rs 900 each, delivery fee Rs 150, no tax, no minimum order. Delivery takes 45 minutes.")
    assert s.add_item("chicken biryani", 2, D("900")).ok
    assert s.set_fees(D("150"), D("0")).ok
    assert s.set_minimum_order(D("0")).ok
    r = s.end("not_ordered", "too late")
    assert not r.ok and "cannot deliver in time" in r.message


def _brief():
    from tests.conftest import _make_brief

    return _make_brief()


def test_zero_said_in_words_or_digits_is_a_none():
    """Replay of 20261130-122949 price_drop_optional: "the minimum order is zero" was refused by the first version of fix 4."""
    assert none_said_in("There is no tax, and the minimum order is zero.") == {"tax", "minimum order"}
    assert none_said_in("The minimum order is zero.") == {"minimum order"}
    assert none_said_in("Delivery fee is 0 and tax is nil.") == {"delivery fee", "tax"}
    assert none_said_in("The delivery charge is Rs 0.") == {"delivery fee"}


# Robustness (noise replay of 395 saved calls, 2026-12-01): Whisper may drop punctuation and keep fillers.

import pytest  # noqa: E402


@pytest.mark.parametrize("line, nones", [
    # punctuation lost: a later amount that belongs to something else does not cancel the none
    ("Delivery fee Rs 150 no tax no minimum 45 minutes", {"tax", "minimum order"}),
    ("delivery fee 150 no tax no minimum order 45 minutes delivery", {"tax", "minimum order"}),
    ("There is no tax and the delivery fee is Rs 150", {"tax"}),
    ("no delivery charge 45 minutes", {"delivery fee"}),
    # still not a none when the amount is the item's own
    ("No the delivery fee is Rs 150", set()),
    ("No, the minimum order is 2200", set()),
    ("No the tax is two hundred", set()),
    # lists still work
    ("And there is no tax or minimum order.", {"tax", "minimum order"}),
    ("no tax, no minimum, delivery fee 150", {"tax", "minimum order"}),
])
def test_nones_without_punctuation(line, nones):
    assert none_said_in(line) == nones


@pytest.mark.parametrize("line", ["No tax, delivery fee included.", "no tax delivery fee extra", "No tax, plus a delivery fee."])
def test_a_fee_that_is_included_or_extra_is_not_a_none(line):
    assert "delivery fee" not in none_said_in(line)
    assert "tax" in none_said_in(line)


@pytest.mark.parametrize("reply", ["Um, no.", "uh no", "Well, no.", "Hmm, nope."])
def test_a_bare_no_with_fillers_still_answers(reply):
    s = OrderSession(_brief(), NOW, listen=True)
    s.agent_said("Is there any tax?")
    s.hear(reply)
    assert s.set_fees(None, D("0")).ok


@pytest.mark.parametrize("line, nones", [
    ("no tax no minimum 150 fee", {"tax", "minimum order"}),  # 150 belongs to "fee"
    ("And there is no minimum order Shall I place your order for two chicken biryani", {"minimum order"}),
    ("there is no tax and there is no minimum order Your order for two chicken biryani will be delivered to House 12 Street 4",
     {"tax", "minimum order"}),
    ("No the delivery fee is 150 total 2250", set()),  # "is 150": linked to the fee
])
def test_nones_without_punctuation_harder_cases(line, nones):
    assert none_said_in(line) == nones


@pytest.mark.parametrize("line", ["No, the tax is five percent.", "no tax is 5%"])
def test_a_percentage_tax_is_not_a_none(line):
    assert "tax" not in none_said_in(line)


@pytest.mark.parametrize("line, nones", [
    ("The delivery fee is Rs 150 and there is no tax or minimum order The chicken biryani is Rs 900 each", {"tax", "minimum order"}),
    ("And there is no tax or minimum order The chicken biryani is RS900", {"tax", "minimum order"}),
    ("No the minimum order is Rs 2200", set()),  # "Rs" is not a new sentence
    ("No the minimum order is RS 2200", set()),
])
def test_a_capital_letter_starts_a_new_sentence_when_punctuation_is_lost(line, nones):
    assert none_said_in(line) == nones


@pytest.mark.parametrize("line, nones", [
    ("There are no taxes.", {"tax"}),
    ("No delivery charges and no taxes today.", {"delivery fee", "tax"}),
    ("We have no delivery fees.", {"delivery fee"}),
])
def test_plural_fees_and_taxes_are_read(line, nones):
    """Scored run 3 terse_staff: the bot asked about "delivery fees or taxes"; plurals were not recognised."""
    assert none_said_in(line) == nones


def test_a_bare_no_to_a_plural_question_answers_it():
    s = OrderSession(_brief(), NOW, listen=True)
    s.agent_said("Are there any taxes?")
    s.hear("no.")
    assert s.set_fees(None, D("0")).ok


@pytest.mark.parametrize("line, nones", [
    ("no tax. 150 fee. no min.", {"tax", "minimum order"}),   # scored run 4 terse_staff: "no min." refused 3 times
    ("no min.", {"minimum order"}),
    ("no tax, 45 min delivery", {"tax"}),                      # "45 min" is minutes, not a minimum
])
def test_min_is_read_as_minimum(line, nones):
    assert none_said_in(line) == nones
