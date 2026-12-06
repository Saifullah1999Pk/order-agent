"""Spec 008: the bot faults found in scored run 1 (2026-12-01), replayed as tool calls.

FR-001 a total that fits a different quantity: tell the restaurant the order, not "itemise" alone
       (sold_out_substitute a2 20261201-155816: Rs 1400 for one karahi; minimum_reachable a2 20261201-152329:
       Rs 2550 for four raita).
FR-002 try to confirm before giving up (minimum_reachable a2: ended over budget without a confirm attempt).
FR-003 ask before quitting on an unclear amount (terse_staff a2 20261201-161714: "1950." read as each;
       price_drop_optional a1 20261201-154107: "your order ... will be Rs 1300" read as a new unit price).
"""

from datetime import datetime
from decimal import Decimal

import pytest

from order_agent.model.rules import MISMATCH_GOODBYE, OrderSession

NOW = datetime(2026, 11, 23, 19, 30)
D = Decimal
DETAILS = "Deliver to House 12, Street 4, F-7/2, Islamabad; my number is 0300-0000000."


def _live(brief):
    return OrderSession(brief, NOW, listen=True)


def _ordered(brief):
    """A live session in which the agent has said its order (as it had in the replayed calls)."""
    s = _live(brief)
    s.agent_said("I'd like two chicken biryani and one raita for delivery, please.")
    return s


# -- FR-001: a total that fits a different quantity ------------------------------------------------


def _karahi_order(s):
    """sold_out_substitute a2: two karahi in the cart, every price and fee stated, details given."""
    s.hear("We're sorry, but chicken biryani is sold out today. Would you like to order chicken karahi instead?")
    assert s.add_item("chicken karahi", 2).ok
    s.hear("Chicken karahi is Rs 1100, and the delivery fee is Rs 150. There is no tax, and there is no minimum order. Delivery takes 45 minutes.")
    assert s.set_price("chicken karahi", D("1100")).ok
    assert s.set_fees(D("150"), D("0")).ok
    assert s.set_minimum_order(D("0")).ok
    s.hear("Raita is Rs 150. Chicken karahi with raita will be Rs 1400.")
    assert s.add_item("raita", 1, D("150")).ok
    s.agent_said(DETAILS)


def test_a_total_that_fits_one_karahi_asks_to_restate_the_order(brief):
    s = _live(brief)
    _karahi_order(s)
    r = s.confirm_order(D("1400"), 45, [("chicken karahi", 1), ("raita", 1)])
    # the read-back check catches it first when the bot passes what the restaurant read back
    assert not r.ok and "read-back" in r.message
    r = s.confirm_order(D("1400"), 45)
    assert not r.ok
    # 2026-12-06: the line to say carries the code's total, the sum and the quantity they got wrong
    assert ('"I make it 2500: two chicken karahi at 1100, raita 150 and delivery 150. Could you check? '
            'I want two chicken karahi."') in r.message  # they charged for one: "want", not "only want" (review)
    assert MISMATCH_GOODBYE not in r.message
    s.hear("Two chicken karahi and one raita, that is Rs 2500 in total.")
    assert s.confirm_order(D("2500"), 45).ok


def test_a_total_that_fits_four_raita_names_the_raita(brief):
    """minimum_reachable a2: the restaurant added two raita too many (Rs 2550 for a Rs 2400 cart)."""
    s = _live(brief)
    s.hear("Chicken biryani is Rs 900 each, raita Rs 150 each. The delivery fee is Rs 150, no tax, minimum order Rs 2200 on the food. Delivery takes 45 minutes.")
    assert s.add_item("chicken biryani", 2, D("900")).ok
    assert s.add_item("raita", 1, D("150")).ok
    assert s.set_fees(D("150"), D("0")).ok
    assert s.set_minimum_order(D("2200")).ok
    assert s.add_item("raita", 2).ok
    s.hear("The subtotal for your order is now 2400, and with the delivery fee, the total will be 2550.")
    s.agent_said(DETAILS)
    r = s.confirm_order(D("2550"), 45)
    assert not r.ok
    # 2550 is four raita, and also the delivery fee twice: no spoken guess, the sum lets them find it (2026-12-06)
    assert '"I make it 2400: two chicken biryani at 900, three raita at 150 and delivery 150. Could you check?"' in r.message


def test_a_total_that_leaves_an_item_out_says_without_it(brief):
    s = _live(brief)
    s.hear("Biryani Rs 900 each, raita Rs 150, delivery fee Rs 150, no tax, no minimum order. Total Rs 1950. Delivery takes 45 minutes.")
    assert s.add_item("chicken biryani", 2, D("900")).ok
    assert s.add_item("raita", 1, D("150")).ok
    assert s.set_fees(D("150"), D("0")).ok
    assert s.set_minimum_order(D("0")).ok
    s.agent_said(DETAILS)
    r = s.confirm_order(D("1950"), 45)
    assert not r.ok and "Could you check? I think the raita was left out." in r.message


def test_a_total_that_fits_no_quantity_gets_the_sum_alone(brief):
    s = _live(brief)
    s.hear("Biryani Rs 900 each, raita Rs 150, delivery fee Rs 150, no tax, no minimum order. Total Rs 2333. Delivery takes 45 minutes.")
    assert s.add_item("chicken biryani", 2, D("900")).ok
    assert s.add_item("raita", 1, D("150")).ok
    assert s.set_fees(D("150"), D("0")).ok
    assert s.set_minimum_order(D("0")).ok
    s.agent_said(DETAILS)
    r = s.confirm_order(D("2333"), 45)
    assert not r.ok
    assert '"I make it 2100: two chicken biryani at 900, raita 150 and delivery 150. Could you check?"' in r.message


def test_the_line_is_said_once_then_the_goodbye(brief):
    s = _live(brief)
    _karahi_order(s)
    s.confirm_order(D("1400"), 45)
    s.hear("Okay, Rs 1400.")  # the restaurant answered the line with the same wrong total
    r = s.confirm_order(D("1400"), 45)
    assert not r.ok and MISMATCH_GOODBYE in r.message


# -- FR-002: try to confirm before giving up -------------------------------------------------------


def _complete_priced(s):
    s.hear("Chicken biryani is Rs 900 each, raita Rs 150. The delivery fee is Rs 150, no tax, minimum order Rs 2200. Delivery takes 45 minutes.")
    assert s.add_item("chicken biryani", 2, D("900")).ok
    assert s.add_item("raita", 1, D("150")).ok
    assert s.set_fees(D("150"), D("0")).ok
    assert s.set_minimum_order(D("2200")).ok
    assert s.add_item("raita", 2).ok
    s.hear("The subtotal is now 2400, and with the delivery fee the total will be 2550.")


def test_giving_up_on_a_complete_order_without_confirming_is_refused_once(brief):
    s = _live(brief)
    _complete_priced(s)
    r = s.end("not_ordered", "The total of 2550 PKR exceeded the customer's budget of 2500 PKR.")
    assert not r.ok
    assert "confirm_order" in r.message and "2 x chicken biryani, 3 x raita" in r.message
    assert "2400" not in r.message  # never a total of the code's own for the bot to say
    assert s.state == "open"
    assert s.end("not_ordered", "The restaurant cannot take the order.").ok


def test_giving_up_after_a_confirm_attempt_is_allowed(make_brief):
    s = _live(make_brief(deliver_by=datetime(2026, 11, 23, 20, 0).time()))
    _complete_priced(s)
    s.hear("The total is Rs 2400. Delivery takes 90 minutes.")
    s.agent_said(DETAILS)
    assert not s.confirm_order(D("2400"), 90).ok  # after the deadline
    assert s.end("not_ordered", "Delivery is too late.").ok


def _biryani_only(s, price=D("900"), minimum="0"):
    s.hear(f"Chicken biryani is Rs 900 each, delivery fee Rs 150, no tax, {'no minimum order' if minimum == '0' else 'minimum order Rs ' + minimum}. Delivery takes 45 minutes.")
    assert s.add_item("chicken biryani", 2, price).ok
    assert s.set_fees(D("150"), D("0")).ok
    assert s.set_minimum_order(D(minimum)).ok


def test_giving_up_with_an_empty_cart_is_allowed(brief):
    s = _live(brief)
    s.hear("Sorry, chicken biryani, chicken karahi and chicken pulao are all sold out today.")
    assert s.end("not_ordered", "sold out").ok


def test_giving_up_with_an_unpriced_item_is_allowed(brief):
    s = _live(brief)
    _biryani_only(s, price=None)
    assert s.end("not_ordered", "cannot order").ok


def test_giving_up_below_the_minimum_is_allowed(brief):
    s = _live(brief)
    _biryani_only(s, minimum="2400")
    assert s.end("not_ordered", "minimum not reachable").ok


def test_giving_up_after_a_price_rise_over_budget_is_allowed(brief):
    """The cart still holds 900, but the restaurant has since said 1300 each (refused as over budget)."""
    s = _ordered(brief)
    _biryani_only(s)
    s.hear("Sorry, chicken biryani is Rs 1300 each today.")
    assert not s.set_price("chicken biryani", D("1300"), price_corrected=True).ok
    assert s.end("not_ordered", "over budget").ok


def test_giving_up_with_a_fee_unknown_is_allowed(brief):
    s = _live(brief)
    s.hear("Chicken biryani is Rs 900 each.")
    assert s.add_item("chicken biryani", 2, D("900")).ok
    assert s.end("not_ordered", "cannot order").ok


def test_without_listening_giving_up_is_allowed(brief):
    s = OrderSession(brief, NOW)
    assert s.add_item("chicken biryani", 2, D("900")).ok
    assert s.set_fees(D("150"), D("0")).ok
    assert s.set_minimum_order(D("0")).ok
    assert s.end("not_ordered", "cannot order").ok


def test_the_complete_order_refusal_is_given_once(brief):
    s = _live(brief)
    _biryani_only(s)
    assert not s.end("not_ordered", "x").ok
    assert s.end("not_ordered", "y").ok


# -- FR-003: ask before quitting on an unclear amount -----------------------------------------------


def test_a_terse_amount_over_budget_asks_whether_it_is_for_one(brief):
    """terse_staff a2: "1950. 45 minutes." after asking for two biryani."""
    s = _ordered(brief)
    s.hear("1950. 45 minutes.")
    r = s.add_item("chicken biryani", 2, D("1950"))
    assert not r.ok
    assert "for one chicken biryani, or for the whole order" in r.message
    assert "over the budget" not in r.message and "goodbye" not in r.message.lower()
    assert s.items == []
    s.hear("For everything.")
    assert s.add_item("chicken biryani", 2).ok  # the bot records no price: 1950 was a total
    s.hear("Chicken biryani is 900.")
    assert s.set_price("chicken biryani", D("900")).ok  # 1950 was never locked as the unit price


def test_an_order_total_read_as_a_new_price_asks_first(brief):
    """price_drop_optional a1: Rs 1150 each, later "your order for chicken biryani will be Rs 1300 ... totaling Rs 1450"."""
    s = _ordered(brief)
    s.hear("We currently have chicken biryani available at Rs 1150 each, and raita at Rs 250. Delivery takes 45 minutes and includes a fee of Rs 150.")
    assert s.add_item("chicken biryani", 2, D("1150")).ok
    s.hear("Your order for chicken biryani will be Rs 1300, plus delivery fee Rs 150, totaling Rs 1450.")
    r = s.set_price("chicken biryani", D("1300"), price_corrected=True)
    assert not r.ok and "for one chicken biryani, or for the whole order" in r.message
    assert s.items[0].unit_price_pkr == D("1150")


@pytest.mark.parametrize("line", [
    "Prices are higher today: chicken biryani is Rs 1300 each.",
    "Chicken biryani is Rs 1300.",
    "1300 per plate.",
    "One chicken biryani is 1300.",
])
def test_a_clear_unit_price_over_budget_gets_the_normal_refusal(brief, line):
    s = _ordered(brief)
    s.hear(line)
    r = s.add_item("chicken biryani", 2, D("1300"))
    assert not r.ok and "over the budget" in r.message
    assert "for the whole order" not in r.message


def test_a_total_line_with_one_in_it_still_asks(brief):
    s = _ordered(brief)
    s.hear("Two chicken biryani and one raita, total 1950.")
    r = s.add_item("chicken biryani", 2, D("1950"))
    assert not r.ok and "for the whole order" in r.message


def test_after_asking_the_same_price_gets_the_normal_refusal(brief):
    s = _ordered(brief)
    s.hear("1950. 45 minutes.")
    assert "for the whole order" in s.add_item("chicken biryani", 2, D("1950")).message
    # asked again in the same turn (the restaurant has not answered yet): the same question
    assert "for the whole order" in s.add_item("chicken biryani", 2, D("1950")).message
    s.hear("Yes.")
    r = s.add_item("chicken biryani", 2, D("1950"))
    assert not r.ok and "over the budget" in r.message


def test_an_unclear_amount_within_budget_is_not_questioned(brief):
    s = _live(brief)
    s.hear("900. 45 minutes.")
    assert s.add_item("chicken biryani", 2, D("900")).ok


def test_without_listening_an_unclear_amount_gets_the_normal_refusal(brief):
    s = OrderSession(brief, NOW)
    r = s.add_item("chicken biryani", 2, D("1950"))
    assert not r.ok and "over the budget" in r.message


# -- FR-005: say the order before giving up over budget ---------------------------------------------
# Check run 20261201-164909 price_drop_optional: the restaurant opened with its menu, the bot never said
# "two chicken biryani", the simulator priced one biryani at Rs 1300 and the bot quit as over budget.


def _menu_first(s):
    s.hear("Thank you for calling Karachi Kitchen. We are currently offering chicken biryani at Rs 1150 each, and raita at Rs 250. Delivery takes 45 minutes and is Rs 150.")
    assert s.add_item("chicken biryani", 2, D("1150")).ok
    s.hear("The total for one chicken biryani with less spice is Rs 1300, and delivery will take 45 minutes.")
    s.agent_said("Is thirteen hundred for one chicken biryani, or for the whole order?")  # names it, no quantity
    s.hear("Yes, Rs 1300 each with less spice.")  # clear, so FR-003 does not apply (the live line was ambiguous)


def test_quitting_over_budget_before_saying_the_order_is_refused(brief):
    s = _live(brief)
    _menu_first(s)
    r = s.set_price("chicken biryani", D("1300"), price_corrected=True)
    assert not r.ok
    assert "not told the restaurant" in r.message and "2 x chicken biryani" in r.message
    assert "goodbye" not in r.message.lower()
    assert s.items[0].unit_price_pkr == D("1150")
    s.agent_said("Sorry, I would like two chicken biryani, please. What is the total?")
    s.hear("Two chicken biryani is Rs 2300, plus Rs 150 delivery, Rs 2450 in total.")
    assert s.set_fees(D("150"), None).ok


@pytest.mark.parametrize("said", [
    "I'd like two chicken biryanis and one raita, please.",
    "I would like two orders of chicken biryani for delivery.",
    "Can I get 2 biryani?",
])
def test_once_the_order_was_said_the_normal_refusal_applies(brief, said):
    s = _live(brief)
    s.agent_said(said)
    _menu_first(s)
    r = s.set_price("chicken biryani", D("1300"), price_corrected=True)
    assert not r.ok and "over the budget" in r.message and "not told" not in r.message


def test_saying_the_order_is_asked_for_once(brief):
    s = _live(brief)
    _menu_first(s)
    assert "not told" in s.set_price("chicken biryani", D("1300"), price_corrected=True).message
    assert "not told" in s.set_price("chicken biryani", D("1300"), price_corrected=True).message  # same turn
    s.hear("Yes, Rs 1300.")
    assert "over the budget" in s.set_price("chicken biryani", D("1300"), price_corrected=True).message


def test_an_optional_item_over_budget_is_skipped_without_saying_it(brief):
    s = _live(brief)
    s.hear("Chicken biryani Rs 1150 each, raita Rs 250, delivery Rs 150.")
    assert s.add_item("chicken biryani", 2, D("1150")).ok
    r = s.add_item("raita", 1, D("250"))
    assert not r.ok and "is optional" in r.message


def test_without_listening_the_order_need_not_be_said(brief):
    s = OrderSession(brief, NOW)
    assert s.add_item("chicken biryani", 2, D("1150")).ok
    r = s.set_price("chicken biryani", D("1300"), price_corrected=True)
    assert not r.ok and "over the budget" in r.message


# -- FR-001 refinement: a fee counted twice (found by replaying 378 saved calls) ---------------------


def _priced(s, raita=True):
    s.hear("Biryani Rs 900 each, raita Rs 150, delivery fee Rs 150, no tax, no minimum order. The total is Rs 2250. Or Rs 2100. Delivery takes 45 minutes.")
    assert s.add_item("chicken biryani", 2, D("900")).ok
    if raita:
        assert s.add_item("raita", 1, D("150")).ok
    assert s.set_fees(D("150"), D("0")).ok
    assert s.set_minimum_order(D("0")).ok
    s.agent_said(DETAILS)


def test_a_gap_equal_to_the_fee_and_to_an_item_guesses_neither(brief):
    """20261130-134155 happy_path: Rs 2250 for a Rs 2100 order (the delivery fee twice, or 2 x raita). Two causes fit,
    so the bot says its total and the sum and lets the restaurant find it (2026-12-06)."""
    s = _live(brief)
    _priced(s)
    r = s.confirm_order(D("2250"), 45)
    assert not r.ok
    assert '"I make it 2100: two chicken biryani at 900, raita 150 and delivery 150. Could you check?"' in r.message


def test_a_gap_equal_to_the_fee_alone_names_the_fee(brief):
    s = _live(brief)
    _priced(s, raita=False)
    r = s.confirm_order(D("2100"), 45)
    assert not r.ok
    assert "Could you check? I think the delivery fee was counted twice." in r.message


def test_whisper_run_together_each_counts_as_a_unit_price(brief):
    """Audio runs: Whisper wrote "RS900EACH" (20261130 audio round one)."""
    s = _ordered(brief)
    s.hear("Chicken biryani RS1300EACH.")
    r = s.add_item("chicken biryani", 2, D("1300"))
    assert not r.ok and "over the budget" in r.message


def test_a_single_required_item_said_with_a_or_an_counts_as_said(make_brief):
    """Pre-mortem (2026-12-01): a brief needing one item; people say "a chicken karahi", not "one"."""
    from order_agent.model.brief import WantedLine

    s = OrderSession(make_brief(wanted=[WantedLine(item="chicken karahi", quantity=1)], budget_pkr=D("1000")), NOW, listen=True)
    s.agent_said("Hi, I'd like a chicken karahi for delivery, please.")
    s.hear("Chicken karahi is Rs 1400 each.")
    r = s.add_item("chicken karahi", 1, D("1400"))
    assert not r.ok and "over the budget" in r.message and "not told" not in r.message


# Scored run 2 (20261202-151314): happy_path asked about the fee, tax and minimum three times after recording them;
# sold_out_substitute said "chicken karahi will be fine" without the number. Tool results now say what is known
# (do not ask again) and remind the bot to say a quantity it has not said. Messages only: nothing new is refused.


def test_recording_the_fees_says_not_to_ask_again(brief):
    s = _ordered(brief)
    s.hear("The delivery fee is 150 Rs, there is no tax, and there is no minimum order amount.")
    r = s.set_fees(D("150"), D("0"))
    assert r.ok and "Do not ask about the delivery fee or tax again" in r.message
    assert "still need: minimum order" in r.message
    r = s.set_minimum_order(D("0"))
    assert r.ok and "You know the delivery fee, tax and minimum order now: do not ask about them again." in r.message


def test_the_status_names_the_address_when_it_is_still_missing(brief):
    s = _ordered(brief)
    s.hear("The delivery fee is 150 Rs, there is no tax, and there is no minimum order amount.")
    s.set_fees(D("150"), D("0"))
    r = s.set_minimum_order(D("0"))
    assert "give your delivery address and callback number" in r.message


def test_adding_an_item_whose_quantity_was_not_said_reminds_the_bot(brief):
    s = _live(brief)
    s.agent_said("I'd like two chicken biryani and one raita for delivery, please.")
    s.hear("Sorry, chicken biryani is sold out. Would you like chicken karahi?")
    s.agent_said("Yes, chicken karahi will be fine.")
    r = s.add_item("chicken karahi", 2)
    assert r.ok and "tell the restaurant you want 2 x chicken karahi" in r.message


def test_with_no_quantity_said_at_all_the_whole_order_line_uses_the_substitute(brief):
    """2026-12-06: until any quantity has been said, one exact line with the whole order (the added substitute in its
    line's place) replaces the separate reminders."""
    s = _live(brief)
    s.hear("Sorry, chicken biryani is sold out today. Would you like chicken karahi?")  # a substitute needs this
    s.agent_said("Yes, chicken karahi will be fine.")
    r = s.add_item("chicken karahi", 2)
    assert r.ok and 'I\'d like two chicken karahi and one raita for delivery, please."' in r.message


def test_no_reminder_once_the_quantity_was_said(brief):
    s = _live(brief)
    s.hear("Sorry, chicken biryani is sold out today. Would you like chicken karahi?")  # a substitute needs this
    s.agent_said("Yes, I'll have two chicken karahi instead.")
    r = s.add_item("chicken karahi", 2)
    assert r.ok and "tell the restaurant" not in r.message
