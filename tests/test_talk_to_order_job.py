"""The talk_to_order job (spec 015): the catalog and ordering capabilities combined for one shop, with the rules about
the whole call, its words and its report. By text, with a fake cart (FR-014)."""

import asyncio
import shutil
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml

from order_agent.jobs.capabilities.base import SubmitResult
from order_agent.jobs.talk_to_order.job import JOB_ENFORCES, TalkToOrderJob
from order_agent.model.vertical import load_vertical

PIZZA = Path("verticals/pizza")
SHOP = load_vertical(PIZZA)
KARACHI = ZoneInfo("Asia/Karachi")
OPEN = datetime(2026, 12, 26, 19, 0, tzinfo=KARACHI)
CLOSED = datetime(2026, 12, 26, 9, 0, tzinfo=KARACHI)


class Cart:
    def __init__(self, answer=SubmitResult.added()):
        self.answer, self.orders = answer, []

    async def submit(self, order):
        self.orders.append(order)
        return self.answer


def job(cart=None, now=OPEN, shop=SHOP):
    return TalkToOrderJob(shop, cart or Cart(), clock=lambda: now)


def run(j, tool, **arguments):
    return asyncio.run(j.dispatch(tool, arguments))


def order_and_confirm(j):
    run(j, "find_item", query="chicken tikka")
    run(j, "set_item", item="chicken-tikka", size="medium", quantity=3)
    run(j, "set_item", item="cola-500ml", quantity=1)
    run(j, "read_back")
    j.said(j.ordering.read_back_text, spoken=False)
    j.heard("Yes, please.")
    return run(j, "submit_order")


def package(tmp_path, change=None, name="policies.yaml"):
    folder = tmp_path / "pizza"
    shutil.copytree(PIZZA, folder)
    if change is not None:
        path = folder / name
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        change(data)
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return load_vertical(folder)


# --- what it is made of


def test_it_is_made_of_the_packages_capabilities_and_its_own_tool():
    j = job()
    assert j.job_id == "talk_to_order" and j.role == "answering"
    assert [s.name for s in j.tool_specs()] == ["find_item", "set_item", "read_back", "submit_order", "end_call"]
    assert j.max_call_secs == 300


def test_a_capability_that_does_not_exist_stops_it_from_starting(tmp_path):
    shop = package(tmp_path, lambda d: d.update(capabilities=["catalog", "ordering", "teleport"]), "vertical.yaml")
    with pytest.raises(ValueError, match="teleport"):
        job(shop=shop)


def test_an_enforced_policy_nobody_checks_stops_it_from_starting(tmp_path):
    shop = package(tmp_path, lambda d: d["enforced"].append({"id": "free-dessert", "rule": "Give a free dessert."}))
    with pytest.raises(ValueError, match="free-dessert"):
        job(shop=shop)


def test_every_enforced_pizza_policy_is_checked_in_code():
    assert SHOP.policies.enforced_ids() <= JOB_ENFORCES | job().ordering.enforces | job().catalog.enforces


def test_every_guidance_rule_is_in_the_instructions():
    words = job().instructions()
    for policy in SHOP.policies.guidance:
        assert policy.rule in words, policy.id
    assert "Demo Pizza" in words and "find_item" in words and "read_back" in words and "rupees" in words


def test_it_greets_as_an_automated_assistant():
    j = job()
    assert j.opening is not None and j.opening.line == "Hi, I'm Demo Pizza's automated assistant. What would you like?"
    assert "automated assistant" in j.opening.text


# --- a whole order


def test_an_order_from_first_word_to_the_cart_and_its_report():
    cart = Cart()
    j = job(cart)
    outcome = order_and_confirm(j)
    assert outcome.ok and len(cart.orders) == 1
    # Changed test (reason): each item also carries its toppings since 2026-12-25 (FR-019), an empty list for none.
    assert cart.orders[0].payload()["items"] == [{"id": "chicken-tikka", "size": "medium", "quantity": 3, "toppings": []},
                                                  {"id": "cola-500ml", "size": None, "quantity": 1, "toppings": []}]
    j.heard("Thanks, bye!")
    j.said(j.closing_line, spoken=False)
    ended = run(j, "end_call", reason="the customer said goodbye")
    assert ended.ok and ended.end == ("ordered", "the customer said goodbye")
    report = j.build_report("ordered", "the customer said goodbye", [], OPEN, OPEN)
    assert report.state == "added" and report.answer == {"status": "added", "reason": ""}
    assert [(line.item_id, line.size, line.quantity, f"{line.price:f}") for line in report.order] == [
        ("chicken-tikka", "medium", 3, "1450"), ("cola-500ml", None, 1, "150")]
    assert f"{report.total:f}" == "4500" and report.order_id
    card = j.result_message(report)
    assert card["type"] == "call_result" and card["outcome"] == "ordered"
    assert [line["text"] for line in card["lines"]] == ["3 medium Chicken Tikka", "1 Cola"]
    assert "added" in j.summary(report)


def test_refused_tool_calls_are_in_the_report():
    j = job()
    run(j, "set_item", item="chicken-tikka", quantity=2)
    run(j, "submit_order")
    report = j.build_report("no_order", "x", [], OPEN, OPEN)
    assert [r.tool for r in report.refused] == ["set_item", "submit_order"]
    assert "size" in report.refused[0].message


def test_a_website_that_does_not_answer_ends_as_unconfirmed():
    j = job(Cart(SubmitResult.unknown("no answer in 10 s")))
    outcome = order_and_confirm(j)
    assert not outcome.ok and "could not confirm" in outcome.message
    j.said(j.closing_line, spoken=False)
    ended = run(j, "end_call", reason="told the customer to check the cart")
    assert ended.ok and ended.end[0] == "unconfirmed"
    report = j.build_report("unconfirmed", "x", [], OPEN, OPEN)
    assert report.answer == {"status": "unknown", "reason": "no answer in 10 s"}


# --- ending


def test_the_call_is_not_ended_while_the_customer_is_still_ordering():
    j = job()
    run(j, "set_item", item="coke", quantity=1)
    outcome = run(j, "end_call", reason="done")
    assert not outcome.ok and "not finished" in outcome.message


def test_a_customer_who_says_goodbye_without_ordering():
    j = job()
    j.heard("No thanks, bye.")
    first = run(j, "end_call", reason="the customer did not want anything")
    assert not first.ok and j.closing_line in first.message  # never in silence: the closing line first
    outcome = run(j, "end_call", reason="the customer did not want anything")
    assert outcome.ok and outcome.end[0] == "no_order"


def test_a_hang_up_sends_nothing_and_is_a_dropped_call():
    cart = Cart()
    j = job(cart)
    run(j, "set_item", item="coke", quantity=1)
    report = j.build_report("call_dropped", j.dropped_reason(), [], OPEN, OPEN)
    assert report.outcome == "call_dropped" and report.state == "open" and cart.orders == []
    assert "1 item" in j.dropped_reason()


def test_the_time_limit_ends_the_call_and_sends_nothing():
    cart = Cart()
    j = job(cart)
    run(j, "set_item", item="coke", quantity=1)
    assert "5 minute limit" in j.time_limit_line
    report = j.build_report("time_limit", "the call reached 5 minutes", [], OPEN, OPEN)
    assert report.outcome == "time_limit" and cart.orders == []


# --- a closed shop (open-hours)
# Changed tests (reason): the demo shop is open all day since 2026-12-25 (Saif: a demo may be in the morning), so the
# rule is checked on a copy of it that opens 12:00 to 23:00.


def with_hours(tmp_path):
    return package(tmp_path, lambda d: d.update(opening_hours={"from": "12:00", "to": "23:00"}), "menu.yaml")


def test_a_closed_shop_says_when_it_opens_and_takes_no_order(tmp_path):
    cart = Cart()
    j = job(cart, now=CLOSED, shop=with_hours(tmp_path))
    assert "12:00" in j.opening.line and "closed" in j.opening.line
    assert "closed" in j.instructions()
    assert run(j, "find_item", query="coke").ok  # questions are still answered
    refused = run(j, "set_item", item="coke", quantity=1)
    assert not refused.ok and "closed" in refused.message and "12:00" in refused.message
    assert cart.orders == []


def test_the_shop_closing_during_the_call_stops_the_order(tmp_path):
    now = [datetime(2026, 12, 26, 22, 58, tzinfo=KARACHI)]
    cart = Cart()
    j = TalkToOrderJob(with_hours(tmp_path), cart, clock=lambda: now[0])
    assert run(j, "set_item", item="coke", quantity=6).ok
    run(j, "read_back")
    j.said(j.ordering.read_back_text, spoken=False)
    j.heard("Yes.")
    now[0] = datetime(2026, 12, 26, 23, 1, tzinfo=KARACHI)
    refused = run(j, "submit_order")
    assert not refused.ok and "closed" in refused.message and cart.orders == []


# --- what may be said (menu-prices, no-discounts, tell-the-truth-about-the-cart)


@pytest.mark.parametrize("sentence", [
    "The medium chicken tikka is 1450 rupees.",
    "A cola is 150 rupees, and it's 500 ml.",
    "Chicken wings come with 6 pieces.",
    "Delivery is 150 rupees and takes about 45 minutes.",
    "We're open all day.",
    "Feel free to ask about anything on the menu.",
    "Shall I add it to your cart?",
])
def test_true_sentences_are_spoken(sentence):
    assert job().spoken_text(sentence) == sentence


def test_the_opening_hours_may_be_spoken(tmp_path):
    """Changed from a case of the list above (reason: the demo shop is open all day since 2026-12-25)."""
    sentence = "We're open from 12 to 23."
    assert job(shop=with_hours(tmp_path)).spoken_text(sentence) == sentence


def test_a_shop_open_all_day_greets_as_open_at_any_hour():
    assert "closed" not in job(now=CLOSED).opening.line


@pytest.mark.parametrize("sentence", [
    "The medium chicken tikka is 1400 rupees.",
    "That comes to 9000 rupees altogether.",
    "I can give you a 10% discount today.",
    "You get a free cola with that.",
    "I've added it to your cart.",
    "Done, it's in your cart.",
])
def test_invented_prices_discounts_and_a_cart_that_is_not_filled_are_not_spoken(sentence):
    j = job()
    assert j.spoken_text(sentence) == ""
    report = j.build_report("no_order", "x", [], OPEN, OPEN)
    assert sentence in report.blocked_sentences


def test_the_read_backs_total_may_be_spoken_and_the_cart_once_it_is_filled():
    j = job()
    run(j, "set_item", item="chicken-tikka", size="medium", quantity=3)
    run(j, "set_item", item="cola-500ml", quantity=1)
    run(j, "read_back")
    assert j.spoken_text(j.ordering.read_back_text) == j.ordering.read_back_text
    assert j.spoken_text("Done, it's in your cart.") == ""
    j.said(j.ordering.read_back_text, spoken=False)
    j.heard("Yes")
    run(j, "submit_order")
    assert j.spoken_text("Done, it's in your cart.") == "Done, it's in your cart."


def test_the_closing_line_ends_the_call_once_the_customer_has_finished():
    j = job()
    ended = []
    j.bind(lambda outcome, reason: ended.append(outcome) or True)
    j.said(j.closing_line, spoken=False)
    closing, _ = j.once_lines()
    assert closing.text == j.closing_line and closing.on_said() is False and ended == []  # not finished yet
    j.heard("That's all, bye.")
    assert closing.on_said() is True and ended == ["no_order"]
    assert not run(j, "end_call", reason="again").ok


def test_the_time_limit_line_ends_the_call_as_time_limit():
    j = job()
    ended = []
    j.bind(lambda outcome, reason: ended.append((outcome, reason)) or True)
    (_, time_up) = j.once_lines()
    assert time_up.text == j.time_limit_line and time_up.on_said() is True
    assert ended == [("time_limit", "the call reached its limit of 5 minutes")]


# --- review of 2026-12-25


def _spoken(j, text):
    """What the session's speech filter lets through of ``text``, sentence by sentence, with the job's once-lines."""
    import re

    from order_agent.controller.speech import SpokenTextGuard

    guard = SpokenTextGuard(j.once_lines(), spoken_text=j.spoken_text)
    return [asyncio.run(guard(sentence, "sentence")) for sentence in re.split(r"(?<=[.!?])\s+", text)]


def test_the_time_limit_and_closing_lines_are_spoken_whole_and_end_the_call():
    for line in ("time_limit_line", "closing_line"):
        j = job()
        ended = []
        j.bind(lambda outcome, reason: ended.append(outcome) or True)
        j.heard("That's all, bye.")
        text = getattr(j, line)
        assert " ".join(_spoken(j, text)) == text, line
        assert ended, line


@pytest.mark.parametrize("sentence", [
    "Sorry, it wasn't added to your cart.",
    "I couldn't confirm it was added to your cart.",
    "Nothing was added to your cart.",
    "I'll put it in your cart once you say yes.",
    "I can add it to your cart when you're ready.",
    "I can't promise any dish is free from nuts.",
    "We have no gluten-free pizzas.",
    "Our pizzas are not sugar free.",
])
def test_true_sentences_about_the_cart_and_allergies_are_spoken(sentence):
    assert job().spoken_text(sentence) == sentence


@pytest.mark.parametrize("sentence", [
    "It's on the house today.", "Pizzas are half price tonight.", "It's buy one get one free.",
    "The drink is complimentary.", "You get a free cola with that.", "That's free of charge.",
])
def test_more_ways_of_offering_a_discount_are_not_spoken(sentence):
    assert job().spoken_text(sentence) == ""


def test_a_hang_up_while_the_order_is_being_sent_reports_no_answer():
    async def scenario():
        class Slow:
            async def submit(self, order):
                await asyncio.sleep(5)

        j = job(Slow())
        await j.dispatch("set_item", {"item": "coke", "quantity": 6})
        await j.dispatch("read_back", {})
        j.said(j.ordering.read_back_text, spoken=False)
        j.heard("Yes.")
        sending = asyncio.ensure_future(j.dispatch("submit_order", {}))
        await asyncio.sleep(0.05)
        report = j.build_report("call_dropped", j.dropped_reason(), [], OPEN, OPEN)
        sending.cancel()
        return report, j

    report, j = asyncio.run(scenario())
    assert report.state == "sending" and report.answer["status"] == "unknown"
    assert "Cart: unknown" in j.summary(report)


# --- toppings (FR-019)


def test_a_topping_price_may_be_spoken():
    sentence = "Extra cheese is 200 rupees."
    assert job().spoken_text(sentence) == sentence


def test_a_pizza_with_toppings_may_be_priced_once_it_is_in_the_order():
    j = job()
    assert run(j, "set_item", item="margherita", size="large", quantity=2, toppings=["extra-cheese"]).ok
    assert j.spoken_text("Each one is 1900 rupees.") == "Each one is 1900 rupees."
    assert j.spoken_text("The two come to 3800 rupees.") == "The two come to 3800 rupees."


def test_the_report_has_the_toppings_and_their_price():
    j = job()
    run(j, "set_item", item="margherita", size="large", quantity=2, toppings=["extra-cheese", "olives"])
    report = j.build_report("no_order", "x", [], OPEN, OPEN)
    (line,) = report.order
    assert line.toppings == ["Extra Cheese", "Olives"] and line.price == 2050
    assert "2 large Margherita with Extra Cheese and Olives" in j.summary(report)


def test_the_recogniser_is_told_the_topping_names():
    assert {"Extra Cheese", "Jalapenos", "jalapeno"} <= set(job().key_terms())


# --- a short "Okay." while a turn's tools run (2026-12-27: replies took 3.8 s typically, most of it tool steps in
# silence; the restaurant job has said one since 2026-12-06)


def test_an_okay_when_the_customers_turn_starts_by_changing_the_order():
    j = job()
    j.heard("One large margherita, please.")
    assert j.acknowledgement(["set_item"], call_over=False) == "Okay."
    assert j.acknowledgement(["read_back"], call_over=False) is None  # once a turn


def test_no_okay_for_a_question_or_the_goodbye_or_before_the_customer_speaks():
    j = job()
    assert j.acknowledgement(["set_item"], call_over=False) is None  # nobody has spoken
    j.heard("How much are the wings?")
    assert j.acknowledgement(["find_item"], call_over=False) is None
    j.heard("Bye.")
    assert j.acknowledgement(["set_item", "end_call"], call_over=False) is None
    j.heard("Yes.")
    assert j.acknowledgement(["submit_order"], call_over=True) is None


def test_the_next_okay_waits_for_the_customer_to_speak_again():
    j = job()
    j.heard("One large margherita.")
    assert j.acknowledgement(["set_item"], call_over=False) == "Okay."
    j.said("Would you like anything else?")
    assert j.acknowledgement(["set_item"], call_over=False) is None


def test_the_agents_own_okay_after_it_is_not_said_twice():
    j = job()
    j.heard("One large margherita.")
    j.acknowledgement(["set_item"], call_over=False)
    assert j.after_acknowledgement("Sure.") == ""  # only a filler: dropped
    assert j.after_acknowledgement("Okay, that's 1 large Margherita.") == "That's 1 large Margherita."
    assert j.after_acknowledgement("Okay, anything else?") == "Okay, anything else?"  # only until one is kept
