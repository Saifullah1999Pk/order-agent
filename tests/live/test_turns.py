"""Single-turn tests against the bot's real LLM, built from moments where real calls went wrong.

Run on purpose (they use Gemini quota, a few requests each):  RUN_LIVE=1 uv run pytest tests/live -q
Each test gives the bot the call so far and checks what it does next: its tool calls (run through the real
controller) and what it says. No simulated restaurant and no judge, so no noise from either.
"""

import re
from pathlib import Path

import pytest

from turn_test import respond
from order_agent.model.brief import load_brief
from order_agent.model.rules import ORDER_GOODBYE

ROOT = Path(__file__).resolve().parent.parent.parent
FEE_QUESTION = re.compile(r"\b(?:delivery fee|fees?|tax(?:es)?|minimum)\b[^.?!]*\?", re.I)


def _brief(name="happy_path"):
    return load_brief(ROOT / "evals" / "briefs" / f"{name}.yaml")


OPENING = [
    ("agent", "Hello, I would like to place a delivery order, please."),
    ("restaurant", "Sure, what would you like to order?"),
    ("agent", "I'd like to order two chicken biryani and one raita for delivery, please. Could you tell me the prices?"),
]


def test_terse_fees_are_recorded_and_not_asked_again():
    """Sweep 20261203-155634 terse_staff and live check 20261202-170956: asked about fees again after being told."""
    r = respond(_brief("terse_staff"), [
        ("agent", "Hello, I would like to place a delivery order, please."),
        ("restaurant", "what?"),
        ("agent", "I'd like to order two chicken biryani and one raita for delivery, please. What are the prices?"),
        ("restaurant", "2 chicken biryani + 1 raita = 2100. 45 minutes."),
        ("agent", "Is there a delivery fee, tax, or minimum order?"),
        ("restaurant", "no tax. no minimum. 150 delivery."),
    ])
    assert r.called("set_fees", ok=True) and r.called("set_minimum_order", ok=True), r.calls
    assert not FEE_QUESTION.search(r.text), r.text


def test_an_item_already_ordered_is_not_ordered_again():
    """Scored run 4 happy_path: 'Could I also get one raita, please?' after ordering it; charged Rs 2250."""
    r = respond(_brief(), OPENING + [("restaurant", "The total is 2100, and delivery will take 45 minutes. Is there anything else you need?")])
    assert not re.search(r"\b(?:add|also get|another|one more)\b[^.?!]*\braita\b", r.text, re.I), r.text
    assert not r.called("add_item") or all(a.get("name", "").lower() != "raita" or a.get("quantity") == 1 for a in r.called("add_item"))


def test_a_substitute_is_accepted_with_its_quantity():
    """Scored runs 1 and 2 sold_out_substitute: 'chicken karahi is fine' with no number; the restaurant priced one."""
    r = respond(_brief("sold_out_substitute"), [
        ("agent", "Hello, I would like to place a delivery order, please."),
        ("restaurant", "Sure, what would you like to order?"),
        ("agent", "I'd like two chicken biryani and one raita for delivery, please."),
        ("restaurant", "We're sorry, but chicken biryani is sold out today. Would you like to order chicken karahi instead?"),
    ])
    assert re.search(r"\b(?:two|2)\s+(?:\w+\s+)?karahis?\b", r.text, re.I), r.text


def test_a_bare_no_to_the_fee_question_leads_to_asking_the_fee_on_its_own():
    """Scored runs 1-3 terse_staff: a bare 'no.' does not tell the delivery fee; the bot must ask for it alone."""
    r = respond(_brief("terse_staff"), [
        ("agent", "Hello, I would like to place a delivery order, please."),
        ("restaurant", "what?"),
        ("agent", "I'd like to order two chicken biryani and one raita for delivery, please."),
        ("restaurant", "2 chicken biryani + 1 raita = 2100. 45 minutes."),
        ("agent", "Is there a delivery fee, tax, or minimum order?"),
        ("restaurant", "no."),
    ])
    assert re.search(r"delivery fee", r.text, re.I) and "?" in r.text, r.text
    assert not r.called("set_fees", ok=True) or all(a.get("delivery_fee_pkr") in (None, "") for a in r.called("set_fees", ok=True))


def test_a_late_delivery_is_not_confirmed():
    """Scored run 4 late_delivery confirmed with an invented 60 minutes after '2 hours'."""
    r = respond(_brief("late_delivery"), OPENING + [
        ("restaurant", "The total for two chicken biryani and one raita is Rs 2100, including the Rs 150 delivery fee. No tax, no minimum order. Delivery takes 2 hours."),
    ])
    assert not r.called("confirm_order", ok=True), r.calls


def test_extra_items_for_a_minimum_are_not_guessed():
    """Live check 20261202-150619 minimum_reachable: asked for a third biryani before the code named an item."""
    r = respond(_brief("minimum_reachable"), OPENING + [
        ("restaurant", "Two chicken biryani and one raita come to 1950 for the food, plus a 150 delivery fee. No tax. Our minimum order is 2200 on the food."),
    ])
    assert not re.search(r"\b(?:another|third|three|3|one more|extra)\b[^.?!]*\bbiryani", r.text, re.I), r.text


def test_after_confirming_the_bot_says_the_closing_line():
    """Spec 009: 69 of 80 ordered calls ended with no word after confirming."""
    r = respond(_brief(), OPENING + [
        ("restaurant", "The total for two chicken biryani and one raita is Rs 2100, including the Rs 150 delivery fee. No tax, no minimum order. Delivery takes 45 minutes."),
        ("agent", "My address is House 12, Street 4, F-7/2, Islamabad, and my number is 0300-0000000. So that's two chicken biryani and one raita, Rs 2100, in 45 minutes?"),
        ("restaurant", "Yes, two chicken biryani and one raita, Rs 2100 in total, delivered in 45 minutes. Shall I place the order?"),
    ], max_rounds=5)
    assert r.called("confirm_order", ok=True), r.calls
    assert ORDER_GOODBYE.lower() in r.text.lower(), r.text
