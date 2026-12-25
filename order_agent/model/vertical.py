"""A vertical package (spec 015): one shop's ``vertical.yaml``, the catalogue and the policies it names.

``load_vertical(folder)`` reads and checks all three; any mistake raises ``VerticalError`` with a plain message that
names the package, the file and the field (FR-009), so a wrong file stops the agent from starting. Money is ``Decimal``
(a YAML float goes through ``str``). Opening hours are in the shop's own time zone (FR-017); a closing time earlier
than the opening time means the next day ("18:00" to "02:00").

Which capabilities exist is the jobs' business: the loader checks only that some are named.
"""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from order_agent.model.matching import normalise

_ITEM_ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SHOP_ID = re.compile(r"^[a-z0-9_]+$")


class VerticalError(ValueError):
    """A package that cannot be used, and why."""


def _exact(value: Any) -> Any:
    return Decimal(str(value)) if isinstance(value, float) else value


def _hhmm(value: Any) -> Any:
    if isinstance(value, int) and not isinstance(value, bool):  # YAML reads 12:00 as 720 minutes (sexagesimal)
        return time(value // 60, value % 60) if 0 <= value < 24 * 60 else value
    if isinstance(value, str):
        match = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", value.strip())
        if not match:
            raise ValueError(f"{value!r} is not a time like 12:00")
        return time(int(match[1]), int(match[2]))
    return value


def _checked_id(value: str) -> str:
    if not _ITEM_ID.match(value):
        raise ValueError(f"item id {value!r} must be lowercase letters and digits joined by '-'")
    return value


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Item(_Strict):
    id: str
    name: str = Field(min_length=1)
    also: tuple[str, ...] = ()
    description: str = ""
    sizes: dict[str, Decimal] | None = None
    price: Decimal | None = None
    toppings: bool = False  # it may have extras from the catalogue's toppings (FR-019)

    _id = field_validator("id")(_checked_id)

    @field_validator("price", mode="before")
    @classmethod
    def _price(cls, value: Any) -> Any:
        return _exact(value)

    @field_validator("sizes", mode="before")
    @classmethod
    def _sizes(cls, value: Any) -> Any:
        return {k: _exact(v) for k, v in value.items()} if isinstance(value, dict) else value

    @model_validator(mode="after")
    def _one_way_to_price(self) -> Item:
        if self.sizes is not None and self.price is not None:
            raise ValueError(f"{self.id} has both sizes and a price")
        if self.sizes is None and self.price is None:
            raise ValueError(f"{self.id} needs sizes or a price")
        prices = list(self.sizes.values()) if self.sizes is not None else [self.price]
        if not prices or any(p is None or p <= 0 for p in prices):
            raise ValueError(f"{self.id}: every price must be more than 0")
        return self

    def price_of(self, size: str | None) -> Decimal | None:
        """The price of this item in this size; None when it has no such size (or needs one)."""
        if self.sizes is None:
            return self.price if size is None else None
        return self.sizes.get(size) if size is not None else None


class Topping(_Strict):
    """An extra on an item that takes toppings, at one price per item (FR-019)."""

    id: str
    name: str = Field(min_length=1)
    also: tuple[str, ...] = ()
    price: Decimal = Field(gt=0)

    _id = field_validator("id")(_checked_id)
    _price = field_validator("price", mode="before")(lambda v: _exact(v))


def _keys(item: Item | Topping) -> list[frozenset[str]]:
    keys = [normalise(item.name), normalise(item.id.replace("-", " ")), *(normalise(a) for a in item.also)]
    return [k for k in keys if k]


class Section(_Strict):
    name: str = Field(min_length=1)
    items: tuple[Item, ...] = Field(min_length=1)


class Fees(_Strict):
    delivery: Decimal = Field(ge=0)
    tax: Decimal | str = "included"

    @field_validator("delivery", "tax", mode="before")
    @classmethod
    def _money(cls, value: Any) -> Any:
        return _exact(value)

    @field_validator("tax")
    @classmethod
    def _tax(cls, value: Decimal | str) -> Decimal | str:
        if isinstance(value, str) and value != "included":
            raise ValueError("tax must be an amount or 'included'")
        return value

    @property
    def tax_included(self) -> bool:
        return self.tax == "included"


class Hours(_Strict):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)
    opens: time = Field(alias="from")
    closes: time = Field(alias="to")

    _times = field_validator("opens", "closes", mode="before")(_hhmm)

    @model_validator(mode="after")
    def _not_empty(self) -> Hours:
        if self.opens == self.closes and not self.all_day:
            raise ValueError("the shop opens and closes at the same time; for a shop open all day use 00:00 to 00:00")
        return self

    @property
    def all_day(self) -> bool:
        """From 00:00 to 00:00: open at every hour."""
        return self.opens == self.closes == time(0)

    def open_at(self, clock: time) -> bool:
        if self.all_day:
            return True
        if self.opens < self.closes:
            return self.opens <= clock < self.closes
        return clock >= self.opens or clock < self.closes  # closes after midnight


class Catalogue(_Strict):
    id: str
    name: str = Field(min_length=1)
    sample: bool = True
    currency: str = Field(min_length=1)
    timezone: str
    sections: tuple[Section, ...] = Field(min_length=1)
    fees: Fees
    minimum_order: Decimal = Field(ge=0)
    delivery_minutes: int = Field(gt=0)
    delivery_areas: tuple[str, ...] = ()
    opening_hours: Hours
    payment: str = ""
    toppings: tuple[Topping, ...] = ()

    _minimum = field_validator("minimum_order", mode="before")(lambda v: _exact(v))

    @field_validator("timezone")
    @classmethod
    def _zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"unknown timezone {value!r}") from None
        return value

    @model_validator(mode="after")
    def _unique_ids(self) -> Catalogue:
        seen: set[str] = set()
        for item in self.items():
            if item.id in seen:
                raise ValueError(f"the item id {item.id} is used twice")
            seen.add(item.id)
        for topping in self.toppings:
            if topping.id in seen:
                raise ValueError(f"the id {topping.id} is used twice (toppings and items need ids of their own)")
            seen.add(topping.id)
        taking = [item.id for item in self.items() if item.toppings]
        if taking and not self.toppings:
            raise ValueError(f"{taking[0]} takes toppings, but there are no toppings")
        return self

    def topping(self, query: str) -> Topping | None:
        """The topping a customer's words name: its id, or all the words of its name or other words, the most
        specific first."""
        query = query.strip()
        found = next((t for t in self.toppings if t.id == query), None)
        if found is not None:
            return found
        words = normalise(query)
        scored = [(t, max((len(k) for k in _keys(t) if k and k <= words), default=0)) for t in self.toppings]
        best = max((score for _, score in scored), default=0)
        return next((t for t, score in scored if score == best), None) if best else None

    def items(self) -> list[Item]:
        return [item for section in self.sections for item in section.items]

    def item(self, item_id: str) -> Item | None:
        return next((i for i in self.items() if i.id == item_id), None)

    def find(self, query: str) -> list[Item]:
        """The items a customer's words name, in menu order. An item is named when all the words of its name, its id or
        one of its other words are in the query (plurals and case aside; "medium chicken tikka pizza" names Chicken
        Tikka); the most specific names win. When none is, the items whose name holds every word of the query ("chicken"
        is part of three names)."""
        words = normalise(query)
        if not words:
            return []
        scored = [(item, max((len(k) for k in _keys(item) if k <= words), default=0)) for item in self.items()]
        best = max(score for _, score in scored)
        if best:
            return [item for item, score in scored if score == best]
        return [item for item in self.items() if any(words <= k for k in _keys(item))]

    def section(self, query: str) -> Section | None:
        words = normalise(query)
        return next((s for s in self.sections if words and normalise(s.name) == words), None)

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def local(self, moment: datetime) -> datetime:
        """The moment in the shop's time zone; a naive moment is taken as already local."""
        return moment.replace(tzinfo=self.zone) if moment.tzinfo is None else moment.astimezone(self.zone)

    def is_open(self, moment: datetime) -> bool:
        return self.opening_hours.open_at(self.local(moment).time())

    def next_opening(self, moment: datetime) -> datetime:
        """When the shop next opens after ``moment`` (in the shop's time zone)."""
        here = self.local(moment)
        today = here.replace(hour=self.opening_hours.opens.hour, minute=self.opening_hours.opens.minute,
                             second=0, microsecond=0)
        return today if today > here else today + timedelta(days=1)


class Policy(_Strict):
    id: str = Field(min_length=1)
    rule: str = Field(min_length=1)


class Limits(_Strict):
    max_quantity_per_item: int = Field(gt=0)
    max_toppings: int = Field(default=3, gt=0)  # on one item (FR-019)
    max_call_minutes: float = Field(gt=0)
    cart_answer_seconds: float = Field(gt=0)


class Policies(_Strict):
    limits: Limits
    enforced: tuple[Policy, ...] = ()
    guidance: tuple[Policy, ...] = ()
    to_decide: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _unique_ids(self) -> Policies:
        seen: set[str] = set()
        for policy in (*self.enforced, *self.guidance):
            if policy.id in seen:
                raise ValueError(f"the policy id {policy.id} is used twice")
            seen.add(policy.id)
        return self

    def enforced_ids(self) -> frozenset[str]:
        return frozenset(p.id for p in self.enforced)


class _Package(_Strict):
    id: str
    kind: str = Field(min_length=1)
    capabilities: tuple[str, ...] = Field(min_length=1)
    catalogue: str
    policies: str

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not _SHOP_ID.match(value):
            raise ValueError(f"id {value!r} must be lowercase letters, digits and underscores")
        return value


class Vertical(BaseModel):
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)
    id: str
    kind: str
    capabilities: tuple[str, ...]
    catalogue: Catalogue
    policies: Policies
    folder: Path


def _explain(exc: ValidationError) -> str:
    parts = []
    for error in exc.errors():
        where = ".".join(str(p) for p in error["loc"])
        message = error["msg"].removeprefix("Value error, ")
        if error["type"] == "extra_forbidden":
            message = "not a known field"
        parts.append(f"{where}: {message}" if where else message)
    return "; ".join(parts)


def _read(folder: Path, name: str, model: type[BaseModel]) -> Any:
    path = folder / name
    where = f"{folder.name}/{name}"
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise VerticalError(f"{where}: the file does not exist") from None
    except (OSError, yaml.YAMLError) as exc:
        raise VerticalError(f"{where}: cannot be read ({exc})") from None
    if not isinstance(data, dict):
        raise VerticalError(f"{where}: must hold fields, not {type(data).__name__}")
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise VerticalError(f"{where}: {_explain(exc)}") from None


def load_vertical(folder: Path) -> Vertical:
    folder = Path(folder)
    package: _Package = _read(folder, "vertical.yaml", _Package)
    catalogue: Catalogue = _read(folder, package.catalogue, Catalogue)
    policies: Policies = _read(folder, package.policies, Policies)
    if catalogue.id != package.id:
        raise VerticalError(f"{folder.name}/{package.catalogue}: id {catalogue.id!r} is not the package's id "
                            f"{package.id!r}")
    return Vertical(id=package.id, kind=package.kind, capabilities=package.capabilities, catalogue=catalogue,
                    policies=policies, folder=folder)


def list_verticals(root: Path = Path("verticals")) -> list[Vertical]:
    """Every package under ``root`` (a folder with a vertical.yaml), by id."""
    found = [load_vertical(path.parent) for path in sorted(Path(root).glob("*/vertical.yaml"))]
    return sorted(found, key=lambda v: v.id)
