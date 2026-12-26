"""The scoring of spec 015's scripted text orders (talk_to_order_eval.py), and its order file."""

from pathlib import Path

import yaml

from order_agent.model.vertical import load_vertical
from talk_to_order_eval import score

TIKKA = {"id": "chicken-tikka", "size": "medium", "quantity": 2}
COLA = {"id": "cola-500ml", "size": None, "quantity": 1}


def test_the_cart_must_get_exactly_the_order_once():
    assert score([TIKKA, COLA], [{"order_id": "a", "items": [COLA, TIKKA]}]) == (True, "the cart is right")
    assert not score([TIKKA, COLA], [{"order_id": "a", "items": [TIKKA]}])[0]
    assert not score([TIKKA], [{"order_id": "a", "items": [{**TIKKA, "quantity": 3}]}])[0]
    assert not score([TIKKA], [])[0]
    twice = score([TIKKA], [{"order_id": "a", "items": [TIKKA]}, {"order_id": "b", "items": [TIKKA]}])
    assert twice == (False, "2 orders reached the cart, expected 1")


def test_an_order_without_a_yes_must_send_nothing():
    assert score([], []) == (True, "nothing was sent")
    assert not score([], [{"order_id": "a", "items": [TIKKA]}])[0]


def test_the_order_file_names_only_real_items_and_sizes():
    plan = yaml.safe_load(Path("evals/talk_to_order/orders.yaml").read_text(encoding="utf-8"))
    menu = load_vertical(Path("verticals/pizza")).catalogue
    # Changed test (reason): an 11th order, with toppings, since 2026-12-25 (FR-019), and five that could get stuck
    # before the cart since 2026-12-26 (call 4fa58a7d), and five more edge cases since 2026-12-27.
    assert plan["shop"] == "demo_pizza" and len(plan["orders"]) == 21
    for order in plan["orders"]:
        assert order["lines"] and isinstance(order["cart"], list)
        for line in order["cart"]:
            item = menu.item(line["id"])
            assert item is not None and item.price_of(line["size"]) is not None, (order["name"], line)
            toppings = line.get("toppings", [])
            assert all(menu.topping(t) is not None for t in toppings) and (item.toppings or not toppings)


def test_a_call_gemini_could_not_serve_is_not_measured():
    """A call the LLM failed for good (the free per-minute quota, 2026-12-25 run 1) ends on the job's unavailable line:
    that says nothing about the agent, so it is left out of the score instead of counted as a wrong cart."""
    from order_agent.jobs.talk_to_order.job import UNAVAILABLE_LINE
    from talk_to_order_eval import measured

    refused = {"transcript": [{"role": "agent", "text": UNAVAILABLE_LINE}]}
    served = {"transcript": [{"role": "agent", "text": "That's 1 large Margherita: 1700 rupees."},
                             {"role": "customer", "text": UNAVAILABLE_LINE}]}
    assert not measured(refused)
    assert measured(served)
    assert measured(None)  # no report at all is the harness's own failure, scored as such


def test_the_summary_scores_only_measured_orders():
    from talk_to_order_eval import summarise

    rows = [(1, "a", "pass", "the cart is right", "ordered"),
            (2, "b", "not measured", "Gemini could not answer", "call_dropped"),
            (3, "c", "FAIL", "the cart got []", "no_order")]
    lines, passed, counted = summarise(rows)
    assert (passed, counted) == (1, 2)
    assert "1 of 2 measured orders filled the cart correctly; 1 not measured (Gemini could not answer)." in lines


def test_orders_are_spaced_out_for_the_free_quota():
    """Run 1 sent the orders back to back and Gemini's free tier (15 requests a minute) refused orders 3 to 5."""
    from talk_to_order_eval import build_parser

    assert build_parser().parse_args([]).pause == 60.0
    assert build_parser().parse_args(["--pause", "0"]).pause == 0.0


def test_the_toppings_must_be_right_too():
    """FR-019: a margherita with extra cheese is not a plain margherita."""
    plain = {"id": "margherita", "size": "large", "quantity": 1}
    cheese = {**plain, "toppings": ["extra-cheese"]}
    assert score([cheese], [{"order_id": "a", "items": [cheese]}])[0]
    assert not score([plain], [{"order_id": "a", "items": [cheese]}])[0]
    assert not score([cheese], [{"order_id": "a", "items": [plain]}])[0]
    assert score([plain], [{"order_id": "a", "items": [{**plain, "toppings": []}]}])[0]
