"""The ordering capability (spec 015, User Stories 1, 2 and 4): set_item, read_back and submit_order, the order's
states, and the clear yes. Text only, with a fake connector (FR-014)."""

import asyncio
from decimal import Decimal
from pathlib import Path

import pytest

from order_agent.jobs.capabilities.base import SubmitResult
from order_agent.jobs.capabilities.ordering import ENFORCES, OrderingCapability, is_clear_yes
from order_agent.model.vertical import load_vertical

SHOP = load_vertical(Path("verticals/pizza"))


class Cart:
    """A website's cart: answers each order as told, keeps what it got."""

    def __init__(self, *answers, delay=0.0, fail=None):
        self.answers = list(answers) or [SubmitResult.added()]
        self.delay, self.fail = delay, fail
        self.orders = []

    async def submit(self, order):
        self.orders.append(order)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise self.fail
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


def ordering(cart=None, **kwargs):
    ids = iter(f"order-{n}" for n in range(1, 100))
    return OrderingCapability(SHOP.catalogue, SHOP.policies.limits, cart or Cart(), new_id=lambda: next(ids), **kwargs)


def run(capability, tool, **arguments):
    return asyncio.run(capability.dispatch(tool, arguments))


def set_item(o, item, quantity, size=None):
    arguments = {"item": item, "quantity": quantity}
    if size is not None:
        arguments["size"] = size
    return run(o, "set_item", **arguments)


def read_back_heard(o):
    """read_back, then the agent says its words, as the customer hears them."""
    outcome = run(o, "read_back")
    assert outcome.ok, outcome.message
    o.said(o.read_back_text)
    return outcome


def confirmed(o, yes="Yes, please."):
    read_back_heard(o)
    o.heard(yes)
    return run(o, "submit_order")


# --- User Story 1: order by voice


def test_an_item_size_and_quantity_is_added_at_the_menu_price():
    o = ordering()
    outcome = set_item(o, "chicken-tikka", 2, "medium")
    assert outcome.ok and "2 medium Chicken Tikka" in outcome.message
    assert o.total() == Decimal(2900)


def test_an_item_can_be_named_instead_of_its_id():
    o = ordering()
    assert set_item(o, "coke", 1).ok
    assert set_item(o, "Chicken Tikka", 1, "Large").ok
    assert [(line.item_id, line.size, line.quantity) for line in o.lines()] == [
        ("cola-500ml", None, 1), ("chicken-tikka", "large", 1)]


def test_an_item_sold_in_sizes_is_not_added_without_one():
    o = ordering()
    outcome = set_item(o, "chicken-tikka", 2)
    assert not outcome.ok and "small, medium or large" in outcome.message and "ask" in outcome.message.lower()
    assert o.lines() == ()


@pytest.mark.parametrize(
    ("item", "quantity", "size", "words"),
    [
        ("sushi", 1, None, "not on the menu"),
        ("chicken-tikka", 1, "family", "small, medium or large"),
        ("coke", 1, "large", "no sizes"),
        ("chicken", 1, None, "which one"),
        ("coke", 21, None, "20"),
        ("coke", -1, None, "0 or more"),
        ("coke", 1.5, None, "whole number"),
        ("coke", "two", None, "whole number"),
        ("", 1, None, "item"),
    ],
)
def test_a_change_the_menu_or_the_limits_do_not_allow_is_refused_with_why(item, quantity, size, words):
    o = ordering()
    outcome = set_item(o, item, quantity, size)
    assert not outcome.ok and words in outcome.message
    assert o.lines() == ()


def test_the_read_back_gives_the_exact_order_and_total():
    o = ordering()
    set_item(o, "chicken-tikka", 3, "medium")
    set_item(o, "coke", 1)
    outcome = run(o, "read_back")
    assert outcome.ok
    assert o.read_back_text == "That's 3 medium Chicken Tikka and 1 Cola: 4500 PKR, plus 150 PKR delivery."
    assert o.read_back_text in outcome.message
    assert o.total() == Decimal(4500)


def test_a_read_back_of_nothing_is_refused():
    outcome = run(ordering(), "read_back")
    assert not outcome.ok and "empty" in outcome.message


def test_a_read_back_below_the_minimum_order_says_so():
    o = ordering()
    set_item(o, "coke", 2)
    assert "minimum order of 800 PKR" in run(o, "read_back").message


def test_after_the_read_back_and_a_yes_the_cart_gets_exactly_those_items_once():
    cart = Cart()
    o = ordering(cart)
    set_item(o, "chicken-tikka", 3, "medium")
    set_item(o, "coke", 1)
    outcome = confirmed(o)
    assert outcome.ok and "added" in outcome.message
    # Changed test (reason): each item also carries its toppings since 2026-12-25 (FR-019), an empty list for none.
    assert [order.payload() for order in cart.orders] == [{
        "order_id": "order-1",
        "items": [{"id": "chicken-tikka", "size": "medium", "quantity": 3, "toppings": []},
                  {"id": "cola-500ml", "size": None, "quantity": 1, "toppings": []}],
    }]
    assert o.state == "added" and o.answer == SubmitResult.added()
    again = run(o, "submit_order")
    assert not again.ok and len(cart.orders) == 1


# --- User Story 2: change your mind


def test_make_it_three_sets_three():
    o = ordering()
    set_item(o, "chicken-tikka", 2, "medium")
    set_item(o, "chicken-tikka", 3, "medium")
    assert [line.quantity for line in o.lines()] == [3]


def test_zero_removes_an_item():
    o = ordering()
    set_item(o, "fries", 1)
    set_item(o, "coke", 1)
    assert set_item(o, "fries", 0).ok
    assert [line.item_id for line in o.lines()] == ["cola-500ml"]


def test_a_size_is_changed_by_setting_the_old_one_to_zero():
    o = ordering()
    set_item(o, "chicken-tikka", 2, "medium")
    set_item(o, "chicken-tikka", 0, "medium")
    set_item(o, "chicken-tikka", 2, "large")
    assert [(line.size, line.quantity) for line in o.lines()] == [("large", 2)]


def test_a_change_after_the_read_back_needs_a_new_read_back_and_a_new_yes():
    cart = Cart()
    o = ordering(cart)
    set_item(o, "coke", 6)
    read_back_heard(o)
    o.heard("Yes.")
    set_item(o, "fries", 1)
    assert o.state == "open"
    outcome = run(o, "submit_order")
    assert not outcome.ok and "read_back" in outcome.message and cart.orders == []
    read_back_heard(o)
    assert not run(o, "submit_order").ok  # the read-back was heard, the yes was not
    o.heard("Yes, add it.")
    assert run(o, "submit_order").ok and len(cart.orders) == 1


# --- User Story 4: when something goes wrong


def test_the_website_cannot_add_it_the_order_stays_open_and_is_not_claimed():
    cart = Cart(SubmitResult.failed("Item unavailable"), SubmitResult.added())
    o = ordering(cart)
    set_item(o, "coke", 6)
    outcome = confirmed(o)
    assert not outcome.ok and "Item unavailable" in outcome.message and "do not say" in outcome.message.lower()
    assert o.state == "open"
    assert not run(o, "submit_order").ok  # again only after a new read-back and yes
    assert confirmed(o).ok
    assert [order.order_id for order in cart.orders] == ["order-1", "order-1"]  # the same unchanged order, the same id


def test_a_changed_order_after_a_failure_gets_a_new_id():
    cart = Cart(SubmitResult.failed("Item unavailable"), SubmitResult.added())
    o = ordering(cart)
    set_item(o, "coke", 6)
    confirmed(o)
    set_item(o, "water-500ml", 10)
    confirmed(o)
    assert [order.order_id for order in cart.orders] == ["order-1", "order-2"]


@pytest.mark.parametrize("cart", [Cart(SubmitResult.unknown("no answer")), Cart(delay=5),
                                  Cart(fail=RuntimeError("the page left"))])
def test_no_answer_is_not_success_and_the_order_is_not_sent_again(cart):
    o = ordering(cart, answer_secs=0.2)
    set_item(o, "coke", 6)
    outcome = confirmed(o)
    assert not outcome.ok and "could not confirm" in outcome.message and "cart" in outcome.message
    assert o.state == "unknown"
    o.heard("Yes, send it again.")
    assert not run(o, "submit_order").ok
    assert not set_item(o, "fries", 1).ok
    assert len(cart.orders) == 1


def test_no_yes_nothing_is_sent():
    cart = Cart()
    o = ordering(cart)
    set_item(o, "coke", 6)
    read_back_heard(o)
    outcome = run(o, "submit_order")
    assert not outcome.ok and "yes" in outcome.message and cart.orders == []


def test_a_yes_to_a_read_back_that_was_cut_off_sends_nothing():
    cart = Cart()
    o = ordering(cart)
    set_item(o, "chicken-tikka", 3, "medium")
    set_item(o, "coke", 1)
    run(o, "read_back")
    o.said("That's 3 medium Chicken Tikka and")  # the customer spoke over the rest
    o.heard("Yes.")
    outcome = run(o, "submit_order")
    assert not outcome.ok and "read back in full" in outcome.message and cart.orders == []
    o.said("1 Cola: 4500 PKR, plus 150 PKR delivery.")  # the rest, said again after the interruption
    o.heard("Yes.")
    assert run(o, "submit_order").ok


def test_the_read_back_may_be_said_in_words_and_in_pieces():
    o = ordering()
    set_item(o, "chicken-tikka", 3, "medium")
    set_item(o, "coke", 1)
    run(o, "read_back")
    o.said("That's three medium chicken tikkas and one cola.")
    o.said("Four thousand five hundred rupees, plus one fifty for delivery.")
    o.heard("yeah go ahead")
    assert run(o, "submit_order").ok


def test_an_unclear_answer_is_not_a_yes():
    cart = Cart()
    o = ordering(cart)
    set_item(o, "coke", 6)
    read_back_heard(o)
    o.heard("hmm, maybe")
    outcome = run(o, "submit_order")
    # Changed test (reason): since 2026-12-26 the refusal gives the exact question to ask again (a local browser order:
    # the agent asked "anything else?" instead, and the customer's yes answered that).
    assert not outcome.ok and "Should I add it to your cart?" in outcome.message and cart.orders == []


def test_a_later_line_that_is_not_a_yes_takes_the_yes_back():
    o = ordering()
    set_item(o, "coke", 6)
    read_back_heard(o)
    o.heard("Yes.")
    o.heard("Wait, one more thing.")
    assert not run(o, "submit_order").ok


@pytest.mark.parametrize("text", ["Yes", "Yes, please.", "yeah go ahead", "Yep!", "Sure.", "Okay, add it.",
                                  "That's right.", "Correct", "yes please add it to my cart", "Ok do it",
                                  "Yes. Thank you."])
def test_clear_yeses(text):
    assert is_clear_yes(text)


@pytest.mark.parametrize("text", ["hmm, maybe", "yes, but no fries", "yes please wait", "No.", "Not yet.",
                                  "Yes? What was the total?", "Yes, make it three.", "Yes, and add a cola.",
                                  "I think so", "", "yes no", "Okay, actually change the size.",
                                  "Yes, remove the fries."])
def test_not_clear_yeses(text):
    assert not is_clear_yes(text)


# --- what it says about itself


def test_its_tools_words_and_policies():
    o = ordering()
    assert o.name == "ordering"
    assert [s.name for s in o.tool_specs()] == ["set_item", "read_back", "submit_order"]
    assert o.enforces == ENFORCES == frozenset({
        "menu-only", "size-needed", "quantity-limit", "read-back-first", "clear-yes", "send-once",
        "no-answer-is-not-success"})
    assert ENFORCES <= SHOP.policies.enforced_ids()
    words = o.instructions()
    assert all(tool in words for tool in ("set_item", "read_back", "submit_order"))
    assert not run(o, "find_item", query="x").ok


def test_a_tool_call_while_the_order_is_being_sent_is_refused():
    async def scenario():
        cart = Cart(delay=0.3)
        o = ordering(cart)
        await o.dispatch("set_item", {"item": "coke", "quantity": 6})
        await o.dispatch("read_back", {})
        o.said(o.read_back_text)
        o.heard("yes")
        sending = asyncio.ensure_future(o.dispatch("submit_order", {}))
        await asyncio.sleep(0.05)
        assert o.state == "sending"
        during = await o.dispatch("set_item", {"item": "fries", "quantity": 1})
        twice = await o.dispatch("submit_order", {})
        assert (await sending).ok
        return during, twice, cart

    during, twice, cart = asyncio.run(scenario())
    assert not during.ok and not twice.ok and len(cart.orders) == 1


# --- review of 2026-12-25


@pytest.mark.parametrize("text", ["yes, add the order to my cart", "yes go ahead and add it", "of course",
                                  "Yes, go ahead.", "Yeah, that's correct."])
def test_more_clear_yeses(text):
    assert is_clear_yes(text)


@pytest.mark.parametrize("text", ["yes, with a coke", "yes, a coke too", "sure, two of them", "ok let me check",
                                  "ok one second", "please repeat that", "ok so what's the total", "please",
                                  "right", "fine", "yes, large", "yes and fries as well", "hang on",
                                  "yes, three"])
def test_more_lines_that_are_not_a_yes(text):
    assert not ordering().heard_as_yes(text)


def test_a_failed_answer_needs_a_new_read_back_before_it_is_sent_again():
    cart = Cart(SubmitResult.failed("Item unavailable"), SubmitResult.added())
    o = ordering(cart)
    set_item(o, "coke", 6)
    assert not confirmed(o).ok
    o.said("Sorry, the website could not take it.")  # not a read-back
    o.said(o.read_back_text)  # the old read-back's words, said again without read_back
    o.heard("Yes, try again.")
    outcome = run(o, "submit_order")
    assert not outcome.ok and "read_back" in outcome.message and len(cart.orders) == 1
    assert confirmed(o).ok and [order.order_id for order in cart.orders] == ["order-1", "order-1"]


# --- toppings (FR-019)


def with_toppings(o, item, quantity, size, *toppings):
    return run(o, "set_item", item=item, quantity=quantity, size=size, toppings=list(toppings))


def test_a_pizza_with_toppings_is_priced_with_them():
    o = ordering()
    outcome = with_toppings(o, "margherita", 2, "large", "extra cheese", "olives")
    assert outcome.ok, outcome.message
    assert o.total() == (Decimal(1700) + 200 + 150) * 2
    assert o.lines()[0].toppings == ("extra-cheese", "olives")


def test_the_same_pizza_with_other_toppings_is_another_line():
    o = ordering()
    with_toppings(o, "margherita", 1, "large", "extra-cheese")
    set_item(o, "margherita", 1, "large")
    assert {(line.toppings, line.quantity) for line in o.lines()} == {(("extra-cheese",), 1), ((), 1)}
    assert o.total() == Decimal(1900) + Decimal(1700)


def test_the_toppings_are_the_same_in_any_order():
    o = ordering()
    with_toppings(o, "margherita", 1, "large", "olives", "extra-cheese")
    with_toppings(o, "margherita", 3, "large", "extra cheese", "olives")
    assert [(line.toppings, line.quantity) for line in o.lines()] == [(("extra-cheese", "olives"), 3)]


def test_the_read_back_names_the_toppings_and_the_total():
    o = ordering()
    with_toppings(o, "margherita", 1, "large", "extra-cheese")
    set_item(o, "cola-500ml", 1)
    run(o, "read_back")
    assert o.read_back_text == "That's 1 large Margherita with Extra Cheese and 1 Cola: 2050 PKR, plus 150 PKR delivery."


def test_a_read_back_without_the_toppings_is_not_heard_in_full():
    o = ordering()
    with_toppings(o, "margherita", 1, "large", "extra-cheese")
    run(o, "read_back")
    o.said("That's 1 large Margherita: 1900 PKR, plus 150 PKR delivery.")
    o.heard("Yes.")
    refused = run(o, "submit_order")
    assert not refused.ok and "in full" in refused.message


@pytest.mark.parametrize("toppings, words", [
    (["pineapple"], "not a topping"),
    (["extra-cheese", "olives", "mushrooms", "jalapenos"], "At most 3"),
    (["extra-cheese", "extra cheese"], "once"),
])
def test_toppings_are_checked(toppings, words):
    o = ordering()
    refused = with_toppings(o, "margherita", 1, "large", *toppings)
    assert not refused.ok and words in refused.message and o.lines() == ()


def test_an_item_that_takes_no_toppings_is_refused_them():
    o = ordering()
    refused = run(o, "set_item", item="fries", quantity=1, toppings=["extra-cheese"])
    assert not refused.ok and "no toppings" in refused.message and o.lines() == ()


def test_toppings_must_be_a_list_of_names():
    refused = run(ordering(), "set_item", item="margherita", quantity=1, size="large", toppings="extra-cheese")
    assert not refused.ok and "list" in refused.message


def test_a_yes_that_names_a_topping_is_not_a_clear_yes():
    o = ordering()
    set_item(o, "margherita", 1, "large")
    read_back_heard(o)
    o.heard("Yes, with extra cheese.")
    assert not run(o, "submit_order").ok


def test_the_website_receives_the_toppings():
    cart = Cart()
    o = ordering(cart)
    with_toppings(o, "margherita", 1, "large", "extra-cheese")
    set_item(o, "cola-500ml", 1)
    assert confirmed(o).ok
    assert cart.orders[0].payload()["items"] == [
        {"id": "margherita", "size": "large", "quantity": 1, "toppings": ["extra-cheese"]},
        {"id": "cola-500ml", "size": None, "quantity": 1, "toppings": []}]


def test_a_yes_after_a_second_read_back_sends_the_order():
    """Saif's call 4fa58a7d (2026-12-26): a no to the read-back, then a yes to the read-back after it, was refused as
    "not heard in full" every time: the second read-back was never counted, and the call went round in circles."""
    cart = Cart()
    o = ordering(cart)
    set_item(o, "margherita", 1, "large")
    read_back_heard(o)
    o.heard("No. You shouldn't.")
    read_back_heard(o)
    o.heard("Yes.")
    outcome = run(o, "submit_order")
    assert outcome.ok, outcome.message
    assert len(cart.orders) == 1


# Saif's demo calls (2026-12-26): a yes the rules missed makes the agent ask again, and the customer says it the same
# way again: it feels stuck.
@pytest.mark.parametrize("text", ["Uh, yes.", "Um, yes please.", "Oh yes.", "Ah, yeah.", "That's correct.",
                                  "That is correct.", "Haan.", "Ji haan.", "Jee haan, add it.", "Sure, why not.",
                                  "Yes, and thank you.", "Yes, and thanks."])
def test_yeses_people_say(text):
    assert is_clear_yes(text)


@pytest.mark.parametrize("text", ["Uh, no.", "Um, wait.", "Haan, but no fries.", "Yes, and a cola.",
                                  "Why not two?", "Mm-hmm.", "Uh."])
def test_still_not_yeses(text):
    assert not is_clear_yes(text)


# The recogniser often splits one answer into two lines ("Yes. Add it to the card." then "Cart.", call 4fa58a7d): a line
# after a yes takes it back only if it changes or doubts the order.
@pytest.mark.parametrize("after", ["Cart.", "Please.", "Thank you.", "Add it to the cart.", "Goodbye."])
def test_a_yes_stays_a_yes_after_a_line_that_changes_nothing(after):
    o = ordering()
    set_item(o, "margherita", 1, "large")
    read_back_heard(o)
    o.heard("Yes.")
    o.heard(after)
    assert run(o, "submit_order").ok


@pytest.mark.parametrize("after", ["Wait, no.", "Actually, make it two.", "And a cola.", "What's the total?",
                                   "Hmm, maybe not.", "No.", "With extra cheese."])
def test_a_yes_is_taken_back_by_a_line_that_changes_or_doubts_the_order(after):
    o = ordering()
    set_item(o, "margherita", 1, "large")
    read_back_heard(o)
    o.heard("Yes.")
    o.heard(after)
    assert not run(o, "submit_order").ok


def test_a_read_back_that_uses_an_items_other_name_is_heard_in_full():
    """'Coke' for Cola, 'cheese pizza' for Margherita: still the order read back, or the call goes round in circles."""
    o = ordering()
    set_item(o, "margherita", 1, "large")
    set_item(o, "cola-500ml", 1)
    run(o, "read_back")
    o.said("That's 1 large cheese pizza and 1 Coke: 1850 rupees, plus 150 rupees delivery.")
    o.heard("Yes.")
    assert run(o, "submit_order").ok


def test_a_read_back_that_leaves_an_item_out_is_not_heard_in_full():
    o = ordering()
    set_item(o, "margherita", 1, "large")
    set_item(o, "cola-500ml", 1)
    run(o, "read_back")
    o.said("That's 1 large Margherita: 1850 rupees, plus 150 rupees delivery.")
    o.heard("Yes.")
    assert not run(o, "submit_order").ok


# A local browser order (2026-12-26): after a "no", the agent asked "Is there anything else you would like to order?"
# and the customer's "Yes." counted as a yes to the cart. A yes counts only as the answer to the cart question.
def test_a_yes_to_another_question_is_not_a_yes_to_the_cart():
    o = ordering()
    set_item(o, "margherita", 1, "large")
    read_back_heard(o)
    o.said("Is there anything else you would like to order?")
    o.heard("Yes.")
    refused = run(o, "submit_order")
    assert not refused.ok and "Should I add it to your cart?" in refused.message


def test_a_yes_after_the_cart_is_asked_again_counts():
    o = ordering()
    set_item(o, "margherita", 1, "large")
    read_back_heard(o)
    o.said("Is there anything else you would like to order?")
    o.heard("No.")
    o.said("Should I add it to your cart?")
    o.heard("Yes.")
    assert run(o, "submit_order").ok


def test_words_after_the_read_back_that_ask_nothing_keep_the_cart_question():
    o = ordering()
    set_item(o, "margherita", 1, "large")
    read_back_heard(o)
    o.said("Delivery takes about 45 minutes.")
    o.heard("Yes, please.")
    assert run(o, "submit_order").ok


def test_the_read_back_gives_the_cart_question_to_ask():
    o = ordering()
    set_item(o, "margherita", 1, "large")
    assert 'Then ask exactly: "Should I add it to your cart?"' in run(o, "read_back").message


def test_a_read_back_that_ends_on_another_question_is_not_the_cart_question():
    o = ordering()
    set_item(o, "margherita", 1, "large")
    run(o, "read_back")
    o.said(o.read_back_text + " Would you like a drink with that?")
    o.heard("Yes.")
    assert not run(o, "submit_order").ok


def test_a_read_back_with_the_cart_question_in_the_same_words():
    o = ordering()
    set_item(o, "margherita", 1, "large")
    run(o, "read_back")
    o.said(o.read_back_text + " Should I add it to your cart?")
    o.heard("Yes.")
    assert run(o, "submit_order").ok


# Scripted order "too many toppings" (2026-12-26): refused four toppings, the agent picked three itself, made a second
# line, and "removed" lines that were not there (each said "Set: no Chicken Tikka"): nine set_item calls in a row.
def test_removing_a_line_that_is_not_in_the_order_is_refused_with_the_real_lines():
    # Changed test (reason): since 2026-12-27 a removal without toppings removes the item's only line (the agent's
    # removal without a size had been refused, and both pizzas were sent); one with other toppings still is refused.
    o = ordering()
    with_toppings(o, "chicken-tikka", 1, "large", "extra-cheese", "olives")
    refused = with_toppings(o, "chicken-tikka", 0, "large", "extra-cheese", "mushrooms")
    assert not refused.ok and "not in the order" in refused.message
    assert "1 large Chicken Tikka with Extra Cheese and Olives" in refused.message
    assert len(o.lines()) == 1


def test_too_many_toppings_says_to_ask_and_set_nothing():
    o = ordering()
    refused = with_toppings(o, "chicken-tikka", 1, "large", "extra-cheese", "olives", "mushrooms", "jalapenos")
    assert not refused.ok and "Set nothing" in refused.message and "which 3" in refused.message
    assert "never choose" in refused.message


# Scripted orders (2026-12-26/27): after "That's all." the agent still offered a side, or asked "Just one cola, that's
# all?", and the customer's yes answered that. The tool's answer says what to do next.
@pytest.mark.parametrize("line", ["One large veggie. That's all.", "that's it", "That's everything, thanks.",
                                  "Nothing else.", "That is all.", "That'll be all."])
def test_set_item_after_the_customer_is_done_says_to_read_back(line):
    o = ordering()
    o.heard(line)
    outcome = set_item(o, "veggie", 1, "large")
    assert outcome.ok and "call read_back next" in outcome.message


@pytest.mark.parametrize("line", ["One large veggie.", "Is that all you have?", "Two of those please."])
def test_set_item_while_the_customer_is_still_ordering_says_nothing_of_it(line):
    o = ordering()
    o.heard(line)
    assert "read_back" not in set_item(o, "veggie", 1, "large").message


def test_a_change_after_the_customer_was_done_still_says_to_read_back():
    """Local browser order (2026-12-27): "That's all." ... "No. Make it a large." and the agent offered fries."""
    o = ordering()
    o.heard("1 small Margherita. That's all.")
    set_item(o, "margherita", 1, "small")
    read_back_heard(o)
    o.heard("No. Make it a large.")
    set_item(o, "margherita", 0, "small")
    assert "call read_back next" in set_item(o, "margherita", 1, "large").message


# Scripted order "a topping taken back off" (2026-12-27): to change the toppings the agent set "margherita" to 0
# without a size, which was refused as a missing size, then set the new one: both pizzas reached the cart.
def test_setting_an_item_to_zero_removes_its_only_line_without_size_or_toppings():
    o = ordering()
    with_toppings(o, "margherita", 1, "large", "extra-cheese", "olives")
    outcome = run(o, "set_item", item="margherita", quantity=0)
    assert outcome.ok and o.lines() == ()


def test_setting_an_item_to_zero_with_several_lines_asks_which():
    o = ordering()
    with_toppings(o, "margherita", 1, "large", "extra-cheese")
    set_item(o, "margherita", 1, "large")
    refused = run(o, "set_item", item="margherita", size="large", quantity=0)
    assert not refused.ok and "with Extra Cheese" in refused.message and len(o.lines()) == 2


def test_setting_an_item_to_zero_by_its_size_and_toppings_removes_that_line():
    o = ordering()
    with_toppings(o, "margherita", 1, "large", "extra-cheese")
    set_item(o, "margherita", 1, "large")
    assert with_toppings(o, "margherita", 0, "large", "extra-cheese").ok
    assert [(line.toppings, line.quantity) for line in o.lines()] == [((), 1)]
