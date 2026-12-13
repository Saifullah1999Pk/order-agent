"""Looking a question up in a restaurant's file (spec 011 Decision 4, the help line). Pure: no I/O, no framework.

``lookup`` finds a dish (its price), a menu section (its dishes) or a fee (delivery fee, tax, minimum order) by name.
Names match as item names match elsewhere (``matching.normalise``: case, word order and plurals do not matter), after
filler words ("the", "what ... do you have", "price of") are dropped; a size in brackets ("(half)") may be left out.
A partial name ("tikka") is not a match: the dish is not on the menu, and ``similar`` names what is.

``file_amounts`` is every number the file holds (prices, fees, minimum, delivery minutes): the only amounts the help
line may say (jobs/help_line/guard.py).
"""

import re
from dataclasses import dataclass
from decimal import Decimal

from order_agent.model.matching import normalise
from order_agent.model.restaurant import Restaurant

_FILLERS = normalise(
    "a an the your you do does have has got is are there what which how much price prices cost costs of for please "
    "any some item items menu on in tell me about kind kinds sort sorts option options i we can get one plate"
)

# Fees as a caller names them -> the Restaurant field.
_FEES = (
    (("delivery fee", "delivery charge", "delivery charges", "delivery cost"), "delivery_fee_pkr", "delivery fee"),
    (("tax", "taxes", "sales tax"), "tax_pkr", "tax"),
    (("minimum order", "minimum", "minimum order amount", "minimum amount"), "minimum_order_pkr", "minimum order"),
)


@dataclass(frozen=True)
class MenuLookup:
    """One lookup: ``found`` with ``item`` and ``price_pkr`` for a dish or fee; ``found`` with ``section`` and its
    ``items`` (name, price) for a section; not found with no item or price, and ``similar`` dish names."""

    query: str
    found: bool
    item: str | None = None
    price_pkr: Decimal | None = None
    section: str | None = None
    items: tuple[tuple[str, Decimal], ...] = ()
    similar: tuple[str, ...] = ()


def _key(text: str) -> frozenset[str]:
    return normalise(text) - _FILLERS


def _without_size(name: str) -> str:
    return re.sub(r"\([^)]*\)", " ", name)


def lookup(restaurant: Restaurant, query: str) -> MenuLookup:
    key = _key(query)
    if not key:
        return MenuLookup(query=query, found=False)
    for section in restaurant.menu:
        for item in section.items:
            if key in (_key(item.name), _key(_without_size(item.name))):
                return MenuLookup(query=query, found=True, item=item.name, price_pkr=item.price_pkr)
    for section in restaurant.menu:
        if key == _key(section.name):
            return MenuLookup(query=query, found=True, section=section.name,
                              items=tuple((item.name, item.price_pkr) for item in section.items))
    for names, field, label in _FEES:
        if any(key == _key(name) for name in names):
            return MenuLookup(query=query, found=True, item=label, price_pkr=getattr(restaurant, field))
    similar = tuple(item.name for section in restaurant.menu for item in section.items if key & _key(item.name))
    return MenuLookup(query=query, found=False, similar=similar)


def price_amounts(restaurant: Restaurant) -> set[Decimal]:
    """Every money amount in the restaurant's file: the prices, the delivery fee, tax and minimum order."""
    amounts = {item.price_pkr for section in restaurant.menu for item in section.items}
    return amounts | {restaurant.delivery_fee_pkr, restaurant.tax_pkr, restaurant.minimum_order_pkr}


def file_amounts(restaurant: Restaurant) -> set[Decimal]:
    """Every amount in the restaurant's file: the money amounts and the delivery minutes."""
    return price_amounts(restaurant) | {Decimal(restaurant.delivery_minutes)}
