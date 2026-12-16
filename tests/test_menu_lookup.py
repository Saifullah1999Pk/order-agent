"""The help line's menu lookup (spec 011 T075, Decision 4): pure, answers only from the restaurant file."""

from decimal import Decimal
from pathlib import Path

import pytest

from order_agent.model.menu_lookup import file_amounts, lookup
from order_agent.model.restaurant import load_restaurant


@pytest.fixture
def bundu():
    return load_restaurant(Path("restaurants/bundu_khan.yaml"))


def test_lookup_exact_dish_returns_file_price(bundu):
    found = lookup(bundu, "malai boti")
    assert found.query == "malai boti"
    assert found.found is True and found.item == "malai boti"
    assert found.price_pkr == Decimal("790") and isinstance(found.price_pkr, Decimal)


def test_lookup_uses_matching_normalise_for_names(bundu):
    """Case, word order, plurals and filler words do not matter; a size in brackets may be left out."""
    assert lookup(bundu, "Malai Botis").item == "malai boti"
    assert lookup(bundu, "boti malai").item == "malai boti"
    assert lookup(bundu, "the naans").item == "naan"
    assert lookup(bundu, "chicken karahi").item == "chicken karahi (half)"
    assert lookup(bundu, "chicken karahi").price_pkr == Decimal("1450")
    assert lookup(bundu, "chicken tikka").item == "chicken tikka"  # not chicken tikka boti


def test_lookup_missing_dish_not_found_and_no_price(bundu):
    for query in ("chicken biryani", "garlic naan", "tikka", ""):
        found = lookup(bundu, query)
        assert found.found is False, query
        assert found.item is None and found.price_pkr is None
    assert "naan" in lookup(bundu, "garlic naan").similar  # what the menu does have, for the agent to offer


def test_lookup_section_lists_items(bundu):
    for query in ("BBQ", "bbq items", "drinks"):
        found = lookup(bundu, query)
        assert found.found is True and found.item is None and found.price_pkr is None
        assert found.section in ("BBQ", "Drinks")
    bbq = lookup(bundu, "What BBQ do you have?")
    assert bbq.section == "BBQ"
    assert bbq.items == (("chicken tikka", Decimal("650")), ("chicken tikka boti", Decimal("720")),
                         ("mutton seekh kabab", Decimal("850")), ("beef seekh kabab", Decimal("780")),
                         ("malai boti", Decimal("790")))


def test_lookup_fees_from_the_file(bundu):
    assert lookup(bundu, "delivery fee").price_pkr == Decimal("150")
    assert lookup(bundu, "delivery charges").price_pkr == Decimal("150")
    assert lookup(bundu, "minimum order").price_pkr == Decimal("1000")
    assert lookup(bundu, "tax").price_pkr == Decimal("250")


def test_file_amounts_include_fee_and_minimum(bundu):
    amounts = file_amounts(bundu)
    assert {Decimal("150"), Decimal("250"), Decimal("1000"), Decimal("45")} <= amounts  # fee, tax, minimum, minutes
    assert {item.price_pkr for section in bundu.menu for item in section.items} <= amounts
    assert Decimal("900") not in amounts


@pytest.mark.parametrize("query", ["menu", "What's on the menu?", "everything", "what do you have", "the whole menu",
                                   "all dishes", "food", "menu sections", "What else do you have?"])
def test_lookup_whole_menu_lists_every_section_with_its_dishes(bundu, query):
    found = lookup(bundu, query)
    assert found.found is True and found.item is None and found.section is None and found.price_pkr is None
    assert [name for name, _ in found.menu] == ["BBQ", "Karahi", "Breads", "Drinks"]
    assert dict(found.menu)["Drinks"] == ("mint lemonade", "sweet lassi")


@pytest.mark.parametrize("query", ["", "the", "price", "how much is", "sushi menu", "something spicy"])
def test_lookup_whole_menu_only_for_a_whole_menu_question(bundu, query):
    found = lookup(bundu, query)
    assert found.found is False and found.menu == ()


def test_whats_is_a_filler_word(bundu):
    assert lookup(bundu, "What's the price of the naan?").item == "naan"


# --- review round 2, M4

@pytest.mark.parametrize("query", ["full menu with prices", "today's menu", "the whole menu today", "menu list with prices"])
def test_more_ways_to_ask_for_the_whole_menu(bundu, query):
    assert [name for name, _ in lookup(bundu, query).menu] == ["BBQ", "Karahi", "Breads", "Drinks"]


@pytest.mark.parametrize(("query", "section"), [
    ("list of drinks", "Drinks"), ("all the drinks", "Drinks"), ("full list of BBQ dishes with prices", "BBQ"),
    ("today's breads", "Breads"), ("drinks section", "Drinks"),
])
def test_more_ways_to_ask_for_a_section(bundu, query, section):
    assert lookup(bundu, query).section == section


@pytest.mark.parametrize(("query", "trait"), [
    ("vegetarian dishes", "vegetarian"), ("something spicy", "spicy"), ("What veg options do you have?", "veg"),
    ("Is the food halal?", "halal"), ("gluten free", "gluten"),
])
def test_a_quality_the_menu_does_not_state_is_unknown(bundu, query, trait):
    found = lookup(bundu, query)
    assert found.found is False and found.unknown == trait and found.similar == ()


def test_a_quality_of_a_dish_on_the_menu_is_unknown_too(bundu):
    found = lookup(bundu, "spicy chicken karahi")
    assert found.unknown == "spicy" and found.similar == ("chicken karahi (half)",)


def test_a_dish_not_on_the_menu_stays_not_on_the_menu(bundu):
    found = lookup(bundu, "vegetarian pizza")
    assert found.found is False and found.unknown is None and found.similar == ()


def test_a_quality_the_menu_does_state_is_found_there(bundu):
    data = bundu.model_dump()
    data["menu"].append({"name": "Vegetarian", "items": [{"name": "daal", "price_pkr": 300}]})
    data["menu"][0]["items"].append({"name": "spicy wings", "price_pkr": 500})
    menu = type(bundu)(**data)
    assert lookup(menu, "vegetarian dishes").section == "Vegetarian"
    assert lookup(menu, "something spicy").unknown is None and lookup(menu, "something spicy").similar == ("spicy wings",)
    assert lookup(menu, "spicy wings").price_pkr == Decimal("500")


@pytest.mark.parametrize("query", ["barbecue", "barbecue section", "Barbeque", "bar-b-q", "bar-b-que", "B.B.Q.", "b b q",
                                   "What do you have in the barbecue section?"])
def test_barbecue_is_bbq(query):
    """Spec 012 review M7: callers say "barbecue", which was "not on the menu"."""
    found = lookup(load_restaurant(Path("restaurants/bundu_khan.yaml")), query)
    assert found.found and found.section == "BBQ"


def test_bar_is_still_only_a_word():
    assert not lookup(load_restaurant(Path("restaurants/bundu_khan.yaml")), "chocolate bar").found
