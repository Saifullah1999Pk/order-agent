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


def test_no_restaurant_name_says_sample():
    """The sample flag carries the label for the page; the name reaches the agent's prompt, so it must not say it."""
    found = list_restaurants(RESTAURANTS)
    assert sorted(r.name for r in found) == ["Bundu Khan", "Crumble"]
    assert not [r.name for r in found if "sample" in r.name.lower()]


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


def test_brief_from_restaurant():
    from datetime import datetime

    from order_agent.model.restaurant import SAMPLE_CUSTOMER, brief_from_restaurant

    restaurant = load_restaurant(Path("restaurants/bundu_khan.yaml"))
    goal = restaurant.goal.model_copy(update={"avoid": ["beef", "fish"]})
    now = datetime(2026, 12, 9, 19, 0)
    brief = brief_from_restaurant(restaurant, goal, now)
    assert brief.menu_mode and brief.wanted == [] and brief.notes == ""
    assert brief.goal == goal.what
    assert brief.restaurant == restaurant.name
    assert brief.budget_pkr == goal.budget_pkr
    assert brief.deliver_by == goal.deliver_by
    assert brief.never == {"beef": ["beef"], "fish": ["fish"]}
    assert brief.call_time == now
    assert brief.customer_name == "Ali Raza"
    assert brief.callback_number == "0300-0000000"
    assert brief.delivery_address == "House 12, Street 4, F-7/2, Islamabad"
    assert SAMPLE_CUSTOMER["customer_name"] == "Ali Raza"


# --- final review #3: a deliver-by time the restaurant can meet

def _bundu() -> Restaurant:
    return load_restaurant(RESTAURANTS / "bundu_khan.yaml")


def _crumble() -> Restaurant:
    return load_restaurant(RESTAURANTS / "crumble.yaml")


@pytest.mark.parametrize(
    "now, restaurant, expected",
    [
        ((12, 0), _bundu, time(22, 0)),    # the file default is later
        ((21, 30), _bundu, time(22, 30)),  # 21:30 + 45 + 15 = 22:30, already on a quarter hour
        ((21, 20), _bundu, time(22, 30)),  # 22:20 rounds up to 22:30
        ((21, 0), _crumble, time(22, 0)),  # 21:55 rounds up to 22:00
        ((23, 0), _bundu, time(0, 0)),     # past midnight: tomorrow's 00:00
    ],
)
def test_suggested_deliver_by(now, restaurant, expected):
    from datetime import datetime

    from order_agent.model.restaurant import suggested_deliver_by

    assert suggested_deliver_by(restaurant(), datetime(2026, 12, 9, *now)) == expected


def test_too_soon_names_the_restaurant_and_a_time():
    from datetime import datetime

    from order_agent.model.restaurant import too_soon

    now = datetime(2026, 12, 9, 21, 30)
    assert too_soon(_bundu(), time(22, 0), now) == (
        "That delivery time is too soon: Bundu Khan needs about 45 minutes. Choose 22:15 or later.")
    assert too_soon(_bundu(), time(22, 15), now) is None
    assert too_soon(_bundu(), time(0, 30), datetime(2026, 12, 9, 23, 0)) is None  # 00:30 is tomorrow
    assert too_soon(_bundu(), time(23, 30), datetime(2026, 12, 9, 23, 0)) == (
        "That delivery time is too soon: Bundu Khan needs about 45 minutes. Choose 23:45 or later.")


@pytest.mark.parametrize(
    "field, value",
    [("delivery_fee_pkr", -1), ("tax_pkr", -1), ("minimum_order_pkr", -1), ("delivery_minutes", 0), ("delivery_minutes", -5)],
)
def test_restaurant_fees_and_minutes_must_be_sensible(field, value):
    """Final review (minor): no negative fees or minimum, and a delivery time above 0."""
    data = _bundu().model_dump()
    data[field] = value
    with pytest.raises(ValidationError):
        Restaurant.model_validate(data)
    data[field] = 0 if field != "delivery_minutes" else 1
    Restaurant.model_validate(data)  # zero fees and a 1-minute delivery are allowed


def test_too_soon_refuses_a_time_that_wrapped_more_than_12_hours_ahead():
    """A stale pre-fill: 22:00 used at 22:10 would read as tomorrow 22:00 (almost 24 h away)."""
    from datetime import datetime

    from order_agent.model.restaurant import too_soon

    assert too_soon(_bundu(), time(22, 0), datetime(2026, 12, 9, 22, 10)) == (
        "That time has passed. Choose 22:55 or later.")
    assert too_soon(_bundu(), time(0, 30), datetime(2026, 12, 9, 23, 0)) is None  # 1.5 h ahead
    assert too_soon(_bundu(), time(22, 0), datetime(2026, 12, 9, 21, 0)) is None


def test_too_soon_accepts_a_same_day_time_more_than_12_hours_ahead():
    """Saif's morning call (2026-12-10 07:17): the 22:00 pre-fill is later today, not a wrapped time."""
    from datetime import datetime

    from order_agent.model.restaurant import too_soon

    assert too_soon(_bundu(), time(22, 0), datetime(2026, 12, 10, 7, 17)) is None
    assert too_soon(_bundu(), time(23, 30), datetime(2026, 12, 10, 6, 0)) is None
