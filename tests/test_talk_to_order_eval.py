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
    assert plan["shop"] == "demo_pizza" and len(plan["orders"]) == 10
    for order in plan["orders"]:
        assert order["lines"] and isinstance(order["cart"], list)
        for line in order["cart"]:
            item = menu.item(line["id"])
            assert item is not None and item.price_of(line["size"]) is not None, (order["name"], line)
