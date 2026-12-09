from datetime import time
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from order_agent.model.restaurant import (
    GoalInput,
    MenuItem,
    MenuSection,
    Restaurant,
    list_restaurants,
    load_restaurant,
)

RESTAURANTS = Path(__file__).resolve().parent.parent / "restaurants"


def _goal(**over):
    data = {"what": "Dinner", "budget_pkr": 1000, "avoid": [], "deliver_by": "22:00"}
    data.update(over)
    return GoalInput(**data)


def test_both_sample_restaurants_load():
    found = list_restaurants(RESTAURANTS)
    assert {r.id for r in found} == {"bundu_khan", "crumble"}
    for r in found:
        assert r.sample is True
        assert all(i.price_pkr > 0 for s in r.menu for i in s.items)


def test_item_names_flatten_sections():
    r = Restaurant(
        id="x", name="X", cuisine="c",
        menu=[
            MenuSection(name="A", items=[MenuItem(name="one", price_pkr=10)]),
            MenuSection(name="B", items=[MenuItem(name="two", price_pkr=20)]),
        ],
        delivery_fee_pkr=0, tax_pkr=0, minimum_order_pkr=0, delivery_minutes=30,
        goal=_goal(),
    )
    assert r.item_names() == ["one", "two"]


def test_goal_rejects_zero_budget():
    with pytest.raises(ValidationError):
        _goal(budget_pkr=0)


def test_goal_rejects_long_what():
    with pytest.raises(ValidationError):
        _goal(what="x" * 301)


def test_goal_drops_blank_avoid_entries():
    assert _goal(avoid=["beef", " "]).avoid == ["beef"]


def test_goal_reads_unquoted_yaml_time():
    import yaml

    data = yaml.safe_load("what: Dinner\nbudget_pkr: 1500.5\navoid: []\ndeliver_by: 21:30\n")
    goal = GoalInput(**data)
    assert goal.deliver_by == time(21, 30)
    assert goal.budget_pkr == Decimal("1500.5")


def test_bad_file_names_the_file(tmp_path):
    (tmp_path / "broken_place.yaml").write_text("name: [unclosed\n", encoding="utf-8")
    with pytest.raises(Exception, match="broken_place.yaml"):
        list_restaurants(tmp_path)


def test_bad_id_refused(tmp_path):
    (tmp_path / "Bad-Name.yaml").write_text("name: X\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Bad-Name"):
        load_restaurant(tmp_path / "Bad-Name.yaml")
