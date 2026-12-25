"""The catalog capability (spec 015, User Story 3): find_item gives an item's description, sizes and prices, or lists a
section; it says plainly when nothing matches, and is never refused."""

import asyncio
from pathlib import Path

import pytest

from order_agent.jobs.capabilities.catalog import CatalogCapability
from order_agent.model.vertical import load_vertical

MENU = load_vertical(Path("verticals/pizza")).catalogue


def find(query):
    return asyncio.run(CatalogCapability(MENU).dispatch("find_item", {"query": query}))


@pytest.mark.parametrize("query", ["chicken tikka", "Chicken Tikka", "chicken-tikka", "tikka pizza",
                                   "large chicken tikka", "chicken tikkas"])
def test_an_item_by_its_name_id_or_other_words(query):
    outcome = find(query)
    assert outcome.ok
    assert "Chicken Tikka (id chicken-tikka)" in outcome.message
    assert "chicken tikka, onion and green pepper" in outcome.message
    assert "small 850 PKR, medium 1450 PKR, large 2050 PKR" in outcome.message
    assert "Chicken Fajita" not in outcome.message


def test_an_item_with_one_price():
    outcome = find("coke")
    assert outcome.ok and "Cola (id cola-500ml): 500 ml. Price 150 PKR (no sizes)." in outcome.message


def test_a_partial_name_lists_every_item_it_could_be():
    message = find("chicken").message
    for name in ("Chicken Tikka", "Chicken Fajita", "Chicken Wings"):
        assert name in message
    assert "Margherita" not in message


def test_a_section_lists_its_items_with_prices():
    message = find("sides").message
    assert "Sides:" in message
    for line in ("Garlic Bread (id garlic-bread)", "350 PKR", "Fries (id fries)", "Chicken Wings (id chicken-wings)"):
        assert line in message
    assert "Margherita" not in message


def test_the_whole_menu():
    message = find("menu").message
    for name in ("Pizzas:", "Sides:", "Drinks:", "Margherita", "Water"):
        assert name in message


@pytest.mark.parametrize("query", ["sushi", "", "   "])
def test_nothing_matches_is_said_plainly_with_no_price(query):
    outcome = find(query)
    assert outcome.ok and "not on the menu" in outcome.message
    assert "PKR" not in outcome.message


def test_its_tool_and_words():
    catalog = CatalogCapability(MENU)
    assert catalog.name == "catalog" and catalog.enforces == frozenset()
    assert [s.name for s in catalog.tool_specs()] == ["find_item"]
    assert "find_item" in catalog.instructions()
    other = asyncio.run(catalog.dispatch("set_item", {}))
    assert not other.ok


def test_a_tool_call_without_a_query_is_refused_with_why():
    outcome = asyncio.run(CatalogCapability(MENU).dispatch("find_item", None))
    assert not outcome.ok and "query" in outcome.message


# --- toppings (FR-019)


def test_a_pizza_says_it_takes_toppings():
    message = find("margherita").message
    assert "Toppings can be added" in message and "toppings" in message


def test_a_side_says_nothing_about_toppings():
    assert "opping" not in find("fries").message


@pytest.mark.parametrize("query", ["toppings", "extra toppings", "Toppings"])
def test_the_toppings_are_listed_with_their_prices(query):
    message = asyncio.run(CatalogCapability(MENU, max_toppings=3).dispatch("find_item", {"query": query})).message
    assert "Extra Cheese (id extra-cheese) 200 PKR" in message and "Extra Chicken (id extra-chicken) 250 PKR" in message
    assert "at most 3" in message and "per pizza" not in message  # the capability knows no shop's words


def test_a_topping_by_its_name():
    message = find("extra cheese").message
    assert "Extra Cheese (id extra-cheese)" in message and "200 PKR" in message and "not on the menu" not in message


def test_the_whole_menu_includes_the_toppings():
    assert "Extra Cheese (id extra-cheese) 200 PKR" in find("menu").message
