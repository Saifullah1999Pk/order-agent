"""A restaurant: its menu, fees, and a ready-made goal for the order page."""

import re
from datetime import datetime, time
from decimal import Decimal
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator

from order_agent.model.brief import OrderBrief, parse_yaml_time

_ID_PATTERN = re.compile(r"^[a-z0-9_]+$")


def _money_without_float(value):
    # Go via str so a YAML float never picks up binary rounding.
    if isinstance(value, float):
        return Decimal(str(value))
    return value


class MenuItem(BaseModel):
    name: str
    price_pkr: Decimal = Field(gt=0)

    _money = field_validator("price_pkr", mode="before")(_money_without_float)


class MenuSection(BaseModel):
    name: str
    items: list[MenuItem] = Field(min_length=1)


class GoalInput(BaseModel):
    what: str = Field(min_length=1, max_length=300)
    budget_pkr: Decimal = Field(gt=0, le=100000)
    avoid: list[str] = Field(default=[], max_length=10)
    deliver_by: time

    _money = field_validator("budget_pkr", mode="before")(_money_without_float)
    _time = field_validator("deliver_by", mode="before")(parse_yaml_time)

    @field_validator("what", mode="before")
    @classmethod
    def _strip_what(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("avoid", mode="before")
    @classmethod
    def _clean_avoid(cls, value):
        if not isinstance(value, list):
            return value
        cleaned = [v.strip() if isinstance(v, str) else v for v in value]
        return [v for v in cleaned if v != ""]

    @field_validator("avoid")
    @classmethod
    def _avoid_length(cls, value):
        if any(len(v) > 40 for v in value):
            raise ValueError("each avoid entry must be 1 to 40 characters")
        return value


class Restaurant(BaseModel):
    id: str
    name: str
    cuisine: str
    sample: bool = True
    menu: list[MenuSection]
    delivery_fee_pkr: Decimal
    tax_pkr: Decimal
    minimum_order_pkr: Decimal
    delivery_minutes: int
    goal: GoalInput

    _money = field_validator(
        "delivery_fee_pkr", "tax_pkr", "minimum_order_pkr", mode="before"
    )(_money_without_float)

    def item_names(self) -> list[str]:
        return [item.name for section in self.menu for item in section.items]


def load_restaurant(path: Path) -> Restaurant:
    path = Path(path)
    if not _ID_PATTERN.match(path.stem):
        raise ValueError(
            f"{path.name}: restaurant file name must be lowercase letters, digits "
            "and underscores"
        )
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return Restaurant(id=path.stem, **data)


def list_restaurants(folder: Path = Path("restaurants")) -> list[Restaurant]:
    found = []
    for path in sorted(Path(folder).glob("*.yaml")):
        try:
            found.append(load_restaurant(path))
        except Exception as exc:
            raise ValueError(f"{path.name}: {exc}") from exc
    return sorted(found, key=lambda r: r.name)


SAMPLE_CUSTOMER = {
    "customer_name": "Ali Raza",
    "callback_number": "0300-0000000",
    "delivery_address": "House 12, Street 4, F-7/2, Islamabad",
}


def brief_from_restaurant(
    restaurant: Restaurant, goal: GoalInput, now: datetime
) -> OrderBrief:
    """A menu-mode brief: the bot picks the dishes to meet the goal."""
    return OrderBrief(
        **SAMPLE_CUSTOMER,
        goal=goal.what,
        restaurant=restaurant.name,
        wanted=[],
        budget_pkr=goal.budget_pkr,
        never={name: [name] for name in goal.avoid},
        deliver_by=goal.deliver_by,
        call_time=now,
        notes="",
    )
