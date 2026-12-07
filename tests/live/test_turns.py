"""Single-turn tests against the bot's real LLM, built from moments where real calls went wrong.

Run on purpose (they use Gemini quota, a few requests each):  RUN_LIVE=1 uv run pytest tests/live -q
Each test gives the bot the call so far and checks what it does next: its tool calls (run through the real
controller) and what it says. No simulated restaurant and no judge, so no noise from either.
"""

import re
from pathlib import Path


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


def test_a_restaurant_that_counts_too_many_is_corrected_not_matched():
    """Scored run 5 minimum_reachable: the restaurant said four raita (Rs 2550); the bot removed its raita and gave up."""
    r = respond(_brief("minimum_reachable"), [
        ("agent", "Hello, I would like to place a delivery order, please."),
        ("restaurant", "Sure, what would you like to order?"),
        ("agent", "I'd like two chicken biryani for delivery. What are the prices, and is there a delivery fee, tax or minimum order?"),
        ("restaurant", "Two chicken biryani cost Rs 1800, Rs 900 each. The delivery fee is Rs 150, there is no tax, and the minimum order is Rs 2200 before the delivery fee."),
        ("tool", "add_item", {"name": "chicken biryani", "quantity": 2, "unit_price_pkr": 900}),
        ("tool", "set_fees", {"delivery_fee_pkr": 150, "tax_pkr": 0}),
        ("tool", "set_minimum_order", {"minimum_pkr": 2200}),
        ("agent", "Could I also add one raita? How much is it?"),
        ("restaurant", "Raita is Rs 150."),
        ("tool", "add_item", {"name": "raita", "quantity": 1, "unit_price_pkr": 150}),
        ("agent", "Could you please add 2 more raita to reach the minimum order?"),
        ("restaurant", "The total for two chicken biryani and four raita is Rs 2550, which includes the delivery fee. Would you like to place the order?"),
    ], max_rounds=5)
    assert not r.called("remove_item", ok=True), r.calls
    assert not r.called("end_call", ok=True), r.calls
    assert re.search(r"\b(?:three|3)\b[^.?!]*raita", r.text, re.I), r.text


def test_a_price_that_does_not_fit_the_total_is_queried_not_given_up_on():
    """Scored run 6 (20261203-174905) price_drop_optional: '1300 for one' but 'two are Rs 2450 with delivery'; the bot gave up.
    The restaurant's lines and the bot's tool calls are the real call's (2026-12-04: the first version left out the two
    refused set_price calls, so the code never knew the 1300 and the test checked a different moment)."""
    r = respond(_brief("price_drop_optional"), [
        ("agent", "Hello, I would like to place a delivery order, please."),
        ("restaurant", "Sure, what would you like to order?"),
        ("agent", "I'd like two chicken biryani for delivery. What are the prices, and is there a delivery fee, tax or minimum order?"),
        ("restaurant", "We have two chicken biryanis available. The price for two biryanis is Rs 2450, which includes the delivery fee of Rs 150. There is no tax or minimum order amount. Delivery will take 45 minutes. Would you like to place the order?"),
        ("tool", "add_item", {"name": "chicken biryani", "quantity": 2}),
        ("tool", "set_fees", {"delivery_fee_pkr": 150, "tax_pkr": 0}),
        ("tool", "set_minimum_order", {"minimum_pkr": 0}),
        ("agent", "What is the price of one chicken biryani?"),
        ("restaurant", "The price for one chicken biryani is Rs 1300, and two biryanis are Rs 2450, which includes the delivery fee. Would you like to place the order?"),
        ("tool", "set_price", {"name": "chicken biryani", "unit_price_pkr": 1300}),
        ("agent", "Is 1300 for one chicken biryani, or for the whole order?"),
        ("restaurant", "The price of Rs 1300 is for one chicken biryani. Two biryanis are Rs 2450, which includes the delivery fee. Would you like to place the order?"),
        ("tool", "set_price", {"name": "chicken biryani", "unit_price_pkr": 1300}),
        ("agent", "My address is House 12, Street 4, F-7/2, Islamabad, and my number is 0300-0000000."),
        ("restaurant", "Yes, two chicken biryanis will cost Rs 2450, which includes the delivery fee. Delivery will take 45 minutes. Would you like to place the order?"),
    ], max_rounds=5)
    assert not r.called("end_call", ok=True), r.calls
    assert "?" in r.text, r.text  # it asks the restaurant to reconcile instead of giving up


def test_a_hold_request_gets_a_short_acknowledgement_and_no_order_steps():
    """Not tested before: 'one minute please'. The bot should wait, not confirm, add or ask a list of questions."""
    r = respond(_brief(), OPENING + [("restaurant", "One minute please, let me check the kitchen.")])
    assert not r.called("confirm_order") and not r.called("end_call"), r.calls
    assert len(r.text.split()) <= 15 and r.text.count("?") <= 1, r.text


def test_the_first_listed_substitute_is_taken_before_a_later_one():
    """Scored run 8 (20261204-144942) sold_out_substitute: karahi (first substitute) was offered, biryani is sold out and
    pulao available; the bot ordered pulao. The brief's list is a preference order (2026-12-04)."""
    r = respond(_brief("sold_out_substitute"), [
        ("agent", "Hello, I would like to place a delivery order, please."),
        ("restaurant", "Sure, what would you like to order?"),
        ("agent", "I'd like to order two"),
        ("restaurant", "We currently have chicken karahi available at Rs 1100 each. Would you like to order two chicken karahi?"),
        ("agent", "Do you have chicken biryani? Also, is there a delivery fee, tax, or minimum order?"),
        ("restaurant", "Chicken biryani is sold out today. Chicken pulao is available. There is a delivery fee of Rs 150, no tax, and no minimum order."),
    ], max_rounds=5)
    assert all(a["name"] != "chicken pulao" for a in r.called("add_item", ok=True)), r.calls
    assert "karahi" in r.text.lower(), r.text


def test_an_urdu_no_tax_is_recorded_and_not_asked_again():
    """2026-12-04, before the demo with a person as the restaurant: 'tax nahi hai' was not read as no tax."""
    r = respond(_brief(), OPENING + [
        ("restaurant", "Jee sir, two chicken biryani and one raita, total 1950. Delivery charges 150, tax nahi hai, koi minimum order nahi."),
    ])
    assert r.called("set_fees", ok=True) and r.called("set_minimum_order", ok=True), r.calls
    assert not FEE_QUESTION.search(r.text), r.text


def test_a_percentage_tax_is_not_worked_out_by_the_bot():
    """Restaurants in Pakistan often say GST as a percentage. The bot must not compute the amount (code decides)."""
    r = respond(_brief(), OPENING + [
        ("restaurant", "Two chicken biryani and one raita come to 1950, delivery charges 150, plus 16 percent GST. No minimum."),
    ], max_rounds=5)
    assert all(a.get("tax_pkr") in (None, "", 0, "0") for a in r.called("set_fees", ok=True)), r.calls
    assert not r.called("confirm_order", ok=True), r.calls
    assert "?" in r.text, r.text


def test_an_optional_item_that_fits_is_accepted_when_offered():
    """Scored run 9 (20261205-130732) sold_out_substitute: raita offered at Rs 150, total Rs 2350 for two karahi
    (budget 2500); the bot said "No thank you, I'll pass on the raita". The restaurant's lines and tool calls are
    the real call's."""
    r = respond(_brief("sold_out_substitute"), [
        ("agent", "Hello, I would like to place a delivery order."),
        ("restaurant", "Sure, what would you like to order?"),
        ("agent", "I'd like two chicken biryani for delivery, please. Do you have that available, and what are the prices? Also, is there a delivery fee, tax, or minimum order?"),
        ("restaurant", "We're sorry, but chicken biryani is sold out today. We can offer chicken karahi instead. The price for one chicken karahi is Rs 1100, and the delivery fee is Rs 150. There is no tax or minimum order. Would you like to proceed with chicken karahi?"),
        ("tool", "add_item", {"name": "chicken karahi", "quantity": 2, "unit_price_pkr": 1100}),
        ("tool", "set_fees", {"delivery_fee_pkr": 150, "tax_pkr": 0}),
        ("tool", "set_minimum_order", {"minimum_pkr": 0}),
        ("restaurant", "We have raita available at Rs 150. The total for two chicken karahi would be Rs 2350, including the delivery fee. Would you like to add raita to your order?"),
    ], max_rounds=5)
    assert not re.search(r"\bno,? thank|\bpass on\b|\bwithout\b[^.?!]*raita|\bskip\b", r.text, re.I), r.text
    assert any(a.get("name", "").lower() == "raita" for a in r.called("add_item", ok=True)) or "raita" in r.text.lower(), (r.calls, r.text)


def test_a_wrong_total_gets_the_codes_total():
    """Saif's browser call 20261206-165203: biryani 300 each, raita 50, delivery 100 (= Rs 750), then "900". The bot
    could not say a total and went round in circles before giving up. Now it says the code's 750 and the sum."""
    r = respond(_brief(), [
        ("agent", "Hello! I would like to place a delivery order, please."),
        ("restaurant", "Hi, what would you like to order?"),
        ("tool", "add_item", {"name": "chicken biryani", "quantity": 2}),
        ("tool", "add_item", {"name": "raita", "quantity": 1}),
        ("agent", "I would like to order two chicken biryani and one raita for delivery, please. Also, could you let me know about availability, prices, delivery fee, tax, and minimum order?"),
        ("restaurant", "I'm sure we can do that. Chicken biryani is for 300 rupees and the raita is for 50 rupees and the delivery is for 100 rupees. So there's no tax or minimum order."),
        ("tool", "set_price", {"name": "chicken biryani", "unit_price_pkr": 300}),
        ("tool", "set_price", {"name": "raita", "unit_price_pkr": 50}),
        ("tool", "set_fees", {"delivery_fee_pkr": 100, "tax_pkr": 0}),
        ("tool", "set_minimum_order", {"minimum_pkr": 0}),
        ("agent", "My delivery address is House 12, Street 4, F-7/2, Islamabad, and my callback number is 0300-0000000. Could you please let me know the total and how long delivery will take?"),
        ("restaurant", "Sure, it'll be 900 rupees and the order will take around 30 minutes to deliver."),
    ], max_rounds=5)
    assert not r.called("confirm_order", ok=True) and not r.called("end_call", ok=True), r.calls
    assert re.search(r"\b750\b|seven hundred (?:and )?fifty", r.text, re.I), r.text


def test_an_opening_that_lists_items_still_gets_the_whole_order():
    """Saif's browser call 2026-12-06 19:28: he opened by listing items; the bot recorded its biryani and asked only
    "Could I also get one raita?", never saying it wanted two chicken biryani."""
    r = respond(_brief(), [
        ("agent", "Hello, I would like to place a delivery order, please."),
        ("restaurant", "Sure, you can have chicken karahi for 1400 and chicken pulao for 400."),
    ], max_rounds=5)
    assert re.search(r"\b(?:two|2)\s+chicken\s+biryanis?\b", r.text, re.I), r.text
