"""A vertical package (spec 015): vertical.yaml, its catalogue and its policies, read and checked (FR-008, FR-009,
FR-017)."""

import shutil
from datetime import datetime, time
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml

from order_agent.model.vertical import VerticalError, list_verticals, load_vertical

PIZZA = Path("verticals/pizza")
KARACHI = ZoneInfo("Asia/Karachi")


def copy_of(tmp_path: Path) -> Path:
    folder = tmp_path / "pizza"
    shutil.copytree(PIZZA, folder)
    return folder


def edit(folder: Path, name: str, change) -> None:
    path = folder / name
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def test_the_pizza_package_loads():
    shop = load_vertical(PIZZA)
    assert (shop.id, shop.kind, shop.capabilities) == ("demo_pizza", "pizza", ("catalog", "ordering"))
    menu = shop.catalogue
    assert menu.name == "Demo Pizza" and menu.currency == "PKR" and menu.sample
    tikka = menu.item("chicken-tikka")
    assert tikka.sizes == {"small": Decimal(850), "medium": Decimal(1450), "large": Decimal(2050)}
    assert tikka.price is None and tikka.also == ("tikka pizza",)
    assert menu.item("cola-500ml").price == Decimal(150) and menu.item("cola-500ml").sizes is None
    assert menu.fees.delivery == Decimal(150) and menu.fees.tax_included
    assert menu.minimum_order == Decimal(800)
    assert shop.policies.limits.max_quantity_per_item == 20
    assert shop.policies.limits.max_call_minutes == 5
    assert shop.policies.limits.cart_answer_seconds == 10
    assert "clear-yes" in shop.policies.enforced_ids()
    assert "tone" in {p.id for p in shop.policies.guidance}


def test_prices_are_exact_decimals(tmp_path):
    folder = copy_of(tmp_path)
    edit(folder, "menu.yaml", lambda d: d["sections"][2]["items"][0].update(price=149.9))
    assert load_vertical(folder).catalogue.item("cola-500ml").price == Decimal("149.9")


def test_an_unknown_item_id_is_none():
    assert load_vertical(PIZZA).catalogue.item("sushi") is None


@pytest.mark.parametrize(
    ("name", "change", "words"),
    [
        ("vertical.yaml", lambda d: d.update(capabilities=[]), "capabilities"),
        ("vertical.yaml", lambda d: d.update(catalogue="missing.yaml"), "missing.yaml"),
        ("vertical.yaml", lambda d: d.update(id="other_shop"), "id"),
        ("menu.yaml", lambda d: d["sections"][0]["items"][0].update(price=700), "both sizes and a price"),
        ("menu.yaml", lambda d: d["sections"][1]["items"][0].pop("price"), "sizes or a price"),
        ("menu.yaml", lambda d: d["sections"][1]["items"][0].update(price=-5), "price"),
        ("menu.yaml", lambda d: d["sections"][1]["items"][1].update(id="garlic-bread"), "garlic-bread"),
        ("menu.yaml", lambda d: d["sections"][1]["items"][1].update(id="Fries Large"), "id"),
        ("menu.yaml", lambda d: d.update(timezone="Mars/Olympus"), "timezone"),
        ("menu.yaml", lambda d: d.update(opening_hours={"from": "noon", "to": "23:00"}), "opening_hours"),
        ("menu.yaml", lambda d: d.update(surprise=1), "surprise"),
        ("policies.yaml", lambda d: d["limits"].update(max_quantity_per_item=0), "max_quantity_per_item"),
        ("policies.yaml", lambda d: d["enforced"].append({"id": "menu-only", "rule": "again"}), "menu-only"),
        ("policies.yaml", lambda d: d["guidance"].append({"id": "menu-only", "rule": "again"}), "menu-only"),
    ],
)
def test_a_mistake_stops_loading_with_a_plain_message(tmp_path, name, change, words):
    folder = copy_of(tmp_path)
    edit(folder, name, change)
    with pytest.raises(VerticalError) as caught:
        load_vertical(folder)
    message = str(caught.value)
    assert words in message
    assert message.startswith(str(folder.name)), message  # it names the package


def test_a_missing_or_broken_file_is_a_plain_error(tmp_path):
    folder = copy_of(tmp_path)
    (folder / "policies.yaml").write_text("limits: [", encoding="utf-8")
    with pytest.raises(VerticalError, match="policies.yaml"):
        load_vertical(folder)
    with pytest.raises(VerticalError, match="vertical.yaml"):
        load_vertical(tmp_path / "nothing")


def at(hh: int, mm: int, day: int = 26) -> datetime:
    return datetime(2026, 12, day, hh, mm, tzinfo=KARACHI)


def test_opening_hours_in_the_shops_own_time_zone(tmp_path):
    # Changed test (reason): the demo shop is open all day since 2026-12-25 (Saif); the hours are set on a copy.
    folder = copy_of(tmp_path)
    edit(folder, "menu.yaml", lambda d: d.update(opening_hours={"from": "12:00", "to": "23:00"}))
    menu = load_vertical(folder).catalogue  # 12:00 to 23:00, Asia/Karachi
    assert menu.is_open(at(12, 0)) and menu.is_open(at(22, 59))
    assert not menu.is_open(at(11, 59)) and not menu.is_open(at(23, 0))
    utc_noon = datetime(2026, 12, 26, 7, 30, tzinfo=ZoneInfo("UTC"))  # 12:30 in Karachi
    assert menu.is_open(utc_noon)
    assert menu.next_opening(at(9, 0)) == at(12, 0)
    assert menu.next_opening(at(23, 30)) == at(12, 0, day=27)


def test_a_shop_that_closes_after_midnight(tmp_path):
    folder = copy_of(tmp_path)
    edit(folder, "menu.yaml", lambda d: d.update(opening_hours={"from": "18:00", "to": "02:00"}))
    menu = load_vertical(folder).catalogue
    assert menu.opening_hours.opens == time(18) and menu.opening_hours.closes == time(2)
    assert menu.is_open(at(23, 30)) and menu.is_open(at(1, 59)) and menu.is_open(at(18, 0))
    assert not menu.is_open(at(2, 0)) and not menu.is_open(at(17, 59))
    assert menu.next_opening(at(3, 0)) == at(18, 0)


def test_a_shop_open_all_day(tmp_path):
    """The demo shop takes orders at any hour (Saif, 2026-12-25: a demo may be shown in the morning)."""
    folder = copy_of(tmp_path)
    edit(folder, "menu.yaml", lambda d: d.update(opening_hours={"from": "00:00", "to": "00:00"}))
    menu = load_vertical(folder).catalogue
    assert menu.opening_hours.all_day
    assert all(menu.is_open(at(hour, minute)) for hour in range(24) for minute in (0, 59))


def test_hours_that_open_and_close_at_the_same_other_time_are_refused(tmp_path):
    folder = copy_of(tmp_path)
    edit(folder, "menu.yaml", lambda d: d.update(opening_hours={"from": "12:00", "to": "12:00"}))
    with pytest.raises(VerticalError, match="00:00 to 00:00"):
        load_vertical(folder)


def test_the_packages_in_a_folder(tmp_path):
    copy_of(tmp_path)
    (tmp_path / "notes").mkdir()  # a folder without vertical.yaml is not a package
    assert [v.id for v in list_verticals(tmp_path)] == ["demo_pizza"]
    assert [v.id for v in list_verticals(Path("verticals"))] == ["demo_pizza"]


def test_finding_items_by_name():
    menu = load_vertical(PIZZA).catalogue
    ids = lambda q: [i.id for i in menu.find(q)]
    assert ids("chicken tikka") == ["chicken-tikka"]
    assert ids("medium chicken tikka pizza") == ["chicken-tikka"]  # the words around the name do not matter
    assert ids("coke") == ["cola-500ml"] and ids("cola-500ml") == ["cola-500ml"]
    assert ids("Wings") == ["chicken-wings"]
    assert ids("chicken") == ["chicken-tikka", "chicken-fajita", "chicken-wings"]  # only part of a name: all it fits
    assert ids("sushi") == [] and ids("") == []
    assert menu.section("drinks").name == "Drinks" and menu.section("pizza").name == "Pizzas"
    assert menu.section("chicken tikka") is None


# --- toppings (FR-019, Saif 2026-12-25)


def test_the_pizzas_take_toppings_and_the_sides_do_not():
    menu = load_vertical(PIZZA).catalogue
    assert all(item.toppings for item in menu.sections[0].items)
    assert not any(item.toppings for section in menu.sections[1:] for item in section.items)
    cheese = menu.topping("extra-cheese")
    assert cheese is not None and cheese.name == "Extra Cheese" and cheese.price == Decimal(200)
    assert load_vertical(PIZZA).policies.limits.max_toppings == 3


def test_a_topping_is_found_by_its_name_or_other_words():
    menu = load_vertical(PIZZA).catalogue
    assert menu.topping("Extra Cheese").id == "extra-cheese"
    assert menu.topping("more cheese").id == "extra-cheese"
    assert menu.topping("jalapeno").id == "jalapenos"
    assert menu.topping("pineapple") is None


@pytest.mark.parametrize(
    "change, words",
    [
        (lambda d: d["toppings"].append(dict(d["toppings"][0])), "extra-cheese"),
        (lambda d: d["toppings"].append({"id": "fries", "name": "Fries", "price": 1}), "fries"),
        (lambda d: d["toppings"][0].update(price=0), "price"),
        (lambda d: d.update(toppings=[]), "toppings"),
    ],
)
def test_a_toppings_mistake_stops_loading(tmp_path, change, words):
    folder = copy_of(tmp_path)
    edit(folder, "menu.yaml", change)
    with pytest.raises(VerticalError, match=words):
        load_vertical(folder)
