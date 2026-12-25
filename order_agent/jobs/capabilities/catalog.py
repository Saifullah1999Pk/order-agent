"""The catalog capability (spec 015): what the shop sells, from its catalogue. One tool, ``find_item``.

It gives an item's description, sizes and prices, lists a section, the toppings (FR-019) or the whole catalogue, and
says plainly when nothing matches. It is never refused (a call without a query is, with why), and it changes nothing.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

from order_agent.controller.tools import ToolOutcome
from order_agent.controller.toolspecs import ToolSpec
from order_agent.model.matching import normalise
from order_agent.model.vertical import Catalogue, Item, Section, Topping

FIND_ITEM = "find_item"
_WHOLE = (frozenset({"menu"}), frozenset({"everything"}), frozenset({"all"}), frozenset({"catalogue"}),
          frozenset({"catalog"}))

FIND_SPEC = ToolSpec(
    name=FIND_ITEM,
    description=("Look up what the shop sells: an item or a topping by its name or other words (its description, sizes "
                 "and prices, and its id for set_item), a section by its name, 'toppings' for the extras, or 'menu' "
                 "for everything."),
    properties={"query": {"type": "string", "description": "An item's or a section's name, as the customer said it"}},
    required=["query"],
)

INSTRUCTIONS = """What the shop sells:
- Look up every item with find_item before you describe it or name its price, even if you think you know. You know \
no prices yourself.
- Say only the prices find_item gave you. Never guess or round a price.
- If find_item says something is not on the menu, say so plainly, with no price."""


def _money(amount: Decimal, currency: str) -> str:
    return f"{amount.normalize():f} {currency}"


def describe(item: Item, currency: str) -> str:
    """One item for the LLM: its name and id, description, and its prices."""
    head = f"{item.name} (id {item.id})"
    if item.description:
        head += f": {item.description}"
    if item.sizes is not None:
        sizes = ", ".join(f"{size} {_money(price, currency)}" for size, price in item.sizes.items())
        text = f"{head}. Sizes: {sizes}. A size must be chosen."
    else:
        text = f"{head}. Price {_money(item.price, currency)} (no sizes)."
    return text + (" Toppings can be added: find_item 'toppings' lists them." if item.toppings else "")


def _topping(topping: Topping, currency: str) -> str:
    return f"{topping.name} (id {topping.id}) {_money(topping.price, currency)}"


def _section(section: Section, currency: str) -> str:
    return f"{section.name}: " + " ".join(describe(item, currency) for item in section.items)


class CatalogCapability:
    name = "catalog"
    enforces: frozenset[str] = frozenset()

    def __init__(self, catalogue: Catalogue, *, max_toppings: int | None = None) -> None:
        self.catalogue = catalogue
        self.max_toppings = max_toppings
        self.lookups: list[str] = []  # each query, for the report

    def instructions(self) -> str:
        return INSTRUCTIONS

    def tool_specs(self) -> tuple[ToolSpec, ...]:
        return (FIND_SPEC,)

    async def dispatch(self, tool: str, arguments: Mapping | None) -> ToolOutcome:
        if tool != FIND_ITEM:
            return ToolOutcome(False, f"{tool} is not a {self.name} tool.")
        query = (arguments or {}).get("query")
        if not isinstance(query, str):
            return ToolOutcome(False, "find_item needs a query: the item's or section's name, as text.")
        self.lookups.append(query)
        return ToolOutcome(True, self.find(query))

    def find(self, query: str) -> str:
        menu, currency = self.catalogue, self.catalogue.currency
        if normalise(query) in _WHOLE:
            return " ".join(_section(s, currency) for s in menu.sections) + (
                " " + self._toppings() if menu.toppings else "")
        section = menu.section(query)
        if section is not None:
            return _section(section, currency)
        if menu.toppings and "topping" in normalise(query):
            return self._toppings()
        items = menu.find(query)
        if not items and (topping := menu.topping(query)) is not None:
            return f"A topping: {_topping(topping, currency)}, on each item it is added to. " + self._toppings()
        if not items:
            return (f"{query.strip() or 'That'!s} is not on the menu. Say so plainly, with no price. The sections are: "
                    f"{', '.join(s.name for s in menu.sections)}.")
        if len(items) == 1:
            return describe(items[0], currency)
        return "Several items fit; ask which one: " + " ".join(describe(i, currency) for i in items)

    def _toppings(self) -> str:
        menu = self.catalogue
        taking = ", ".join(item.name for item in menu.items() if item.toppings)
        limit = f", at most {self.max_toppings} on one" if self.max_toppings else ""
        return (f"Toppings, each at its price on each item it is added to{limit}: "
                + ", ".join(_topping(t, menu.currency) for t in menu.toppings) + f". They go on: {taking}.")

    def heard(self, text: str) -> None:
        pass

    def said(self, text: str) -> None:
        pass
