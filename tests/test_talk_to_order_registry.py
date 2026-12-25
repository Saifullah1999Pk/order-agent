"""The talk_to_order job in the job registry (spec 015 T007), and the same job for a second made-up shop that sells
something other than pizza, with only its package files (SC-005)."""

import asyncio
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from order_agent.jobs.capabilities.base import SubmitResult
from order_agent.jobs.registry import HELP_LINE, RESTAURANT_ORDER, TALK_TO_ORDER, JobRegistry
from order_agent.jobs.talk_to_order.job import TalkToOrderJob
from order_agent.model.vertical import load_vertical

BAKERY = Path("tests/fixtures/verticals")
NOW = datetime(2026, 12, 26, 19, 0)


class Cart:
    def __init__(self):
        self.orders = []

    async def submit(self, order):
        self.orders.append(order)
        return SubmitResult.added()


def test_the_registry_has_the_job_but_the_call_page_does_not_offer_it():
    registry = JobRegistry()
    assert registry.descriptor(TALK_TO_ORDER).title == "Talk to order"
    assert [panel["job_id"] for panel in registry.page_data(NOW)] == [RESTAURANT_ORDER, HELP_LINE]


def test_its_page_data_is_each_shop_and_its_menu():
    panel = JobRegistry().descriptor(TALK_TO_ORDER).page_data(NOW)
    assert panel["job_id"] == TALK_TO_ORDER and panel["fields"] == []
    (shop,) = panel["choices"]
    assert (shop["id"], shop["name"], shop["currency"]) == ("demo_pizza", "Demo Pizza", "PKR")
    pizzas = shop["sections"][0]
    assert pizzas["name"] == "Pizzas"
    tikka = next(i for i in pizzas["items"] if i["id"] == "chicken-tikka")
    assert tikka == {"id": "chicken-tikka", "name": "Chicken Tikka", "description": "chicken tikka, onion and green pepper",
                     "sizes": {"small": "850", "medium": "1450", "large": "2050"}, "price": None,
                     "toppings": True}  # changed test (reason): items say whether they take toppings (FR-019)
    cola = shop["sections"][2]["items"][0]
    assert cola["price"] == "150" and cola["sizes"] is None
    assert {f["label"] for f in shop["facts"]} >= {"Delivery fee", "Minimum order", "Open"}
    assert {"label": "Open", "value": "All day"} in shop["facts"]  # 00:00 to 00:00 (since 2026-12-25)
    # toppings (FR-019): the page prices them itself, and knows which items take them
    assert {"id": "extra-cheese", "name": "Extra Cheese", "price": "200"} in shop["toppings"]
    assert tikka_takes(shop) == (True, False)


def tikka_takes(shop):
    items = {i["id"]: i for section in shop["sections"] for i in section["items"]}
    return items["chicken-tikka"]["toppings"], items["fries"]["toppings"]


def test_a_call_request_names_a_shop_and_nothing_else():
    registry = JobRegistry()
    request = registry.parse_request({"job_id": TALK_TO_ORDER, "choice_id": "demo_pizza"})
    assert (request.job_id, request.choice_id, request.fields) == (TALK_TO_ORDER, "demo_pizza", {})
    with pytest.raises(ValueError, match="unknown shop"):
        registry.parse_request({"job_id": TALK_TO_ORDER, "choice_id": "nowhere"})
    with pytest.raises(ValueError, match="no fields"):
        registry.parse_request({"job_id": TALK_TO_ORDER, "choice_id": "demo_pizza", "fields": {"x": 1}})


def test_the_job_is_built_with_the_heads_connector():
    registry = JobRegistry()
    request = registry.parse_request({"job_id": TALK_TO_ORDER, "choice_id": "demo_pizza"})
    cart = Cart()
    job = registry.create(request, NOW, {"connector": cart})
    assert isinstance(job, TalkToOrderJob) and job.shop.id == "demo_pizza" and job.ordering.connector is cart
    with pytest.raises(ValueError, match="connector"):
        registry.create(request, NOW, {})


def test_a_second_shop_that_sells_cakes_needs_only_its_package():
    registry = JobRegistry(verticals_dir=BAKERY)
    request = registry.parse_request({"job_id": TALK_TO_ORDER, "choice_id": "demo_bakery"})
    cart = Cart()
    job = registry.create(request, NOW, {"connector": cart})
    job._clock = lambda: datetime(2026, 12, 26, 11, 0, tzinfo=ZoneInfo("Europe/London"))

    def run(tool, **arguments):
        return asyncio.run(job.dispatch(tool, arguments))

    assert "Carrot Cake (id carrot-cake)" in run("find_item", query="carrot").message
    refused = run("set_item", item="carrot-cake", quantity=2)
    assert not refused.ok and "slice or whole" in refused.message
    assert run("set_item", item="carrot-cake", size="whole", quantity=1).ok
    assert run("set_item", item="flat white", quantity=2).ok
    assert not run("set_item", item="espresso", quantity=13).ok  # its own limit, 12
    run("read_back")
    assert job.ordering.read_back_text == "That's 1 whole Carrot Cake and 2 Flat White: 34.8 GBP, plus 3 GBP delivery."
    job.said(job.ordering.read_back_text, spoken=False)
    job.heard("Yes please.")
    assert run("submit_order").ok
    # Changed test (reason): each item also carries its toppings since 2026-12-25 (FR-019), an empty list for none.
    assert cart.orders[0].payload()["items"] == [{"id": "carrot-cake", "size": "whole", "quantity": 1, "toppings": []},
                                                 {"id": "flat-white", "size": None, "quantity": 2, "toppings": []}]
    assert "pounds" in job.instructions() and "Demo Bakery" in job.instructions()
    assert job.max_call_secs == 240


def test_the_bakery_package_is_a_valid_package():
    shop = load_vertical(BAKERY / "bakery")
    assert shop.catalogue.item("lemon-drizzle").price_of("slice") == shop.catalogue.item("lemon-drizzle").sizes["slice"]
