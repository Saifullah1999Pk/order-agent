"""The ordering capability (spec 015): change an order, read it back, confirm it and send it.

Tools: ``set_item`` (an item and size to a quantity; 0 removes it), ``read_back`` (the exact order and total to say)
and ``submit_order`` (sends it through the connector). The order's states (spec "What happens to an order"):

- **open**: being put together. ``read_back`` gives the words to say; once the customer has heard them in full
  (``said`` brings every item's name and the total), it is **read back**.
- **read back**: a clear yes from the customer after it (``heard``, ``is_clear_yes``) lets ``submit_order`` send it:
  **sending**. Any change goes back to open, and needs a new read-back and a new yes.
- **sending**: the website answers ``added`` (**added**, finished), ``failed`` (back to **open**: the agent says so,
  and an unchanged order sent again keeps its id), or nothing in time (**unknown**, finished: never sent again).

Every change is checked here: only the catalogue's items and sizes, a size chosen by the customer, at most the
package's quantity limit. Totals are worked out with ``Decimal`` (FR-004).
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Literal

from order_agent.controller.tools import ToolOutcome
from order_agent.controller.toolspecs import ToolSpec
from order_agent.jobs.capabilities.base import ConfirmedOrder, OrderConnector, OrderLine, SubmitResult
from order_agent.model.matching import normalise
from order_agent.model.spoken_numbers import amounts_in
from order_agent.model.vertical import Catalogue, Item, Limits

SET_ITEM, READ_BACK, SUBMIT_ORDER = "set_item", "read_back", "submit_order"

ENFORCES = frozenset({"menu-only", "size-needed", "quantity-limit", "read-back-first", "clear-yes", "send-once",
                      "no-answer-is-not-success"})

State = Literal["open", "read_back", "sending", "added", "unknown"]

TOOL_SPECS = (
    ToolSpec(
        name=SET_ITEM,
        description=("Set one item, in one size, to a quantity in the order. Setting 3 after 2 gives 3; 0 removes it. "
                     "To change a size, set the old size to 0 and the new size to the quantity."),
        properties={
            "item": {"type": "string", "description": "The item's id from find_item (or its name)"},
            "size": {"type": "string", "description": "The size the customer chose; leave out for an item without sizes"},
            "quantity": {"type": "integer", "description": "How many in all, 0 to remove"},
        },
        required=["item", "quantity"],
    ),
    ToolSpec(name=READ_BACK, description="The exact order and total to say to the customer before asking them to agree.",
             properties={}, required=[]),
    ToolSpec(name=SUBMIT_ORDER,
             description="Send the order to the customer's cart, only after a clear yes to the full read-back.",
             properties={}, required=[]),
)

INSTRUCTIONS = """Taking the order:
- Change the order only with set_item. If an item comes in sizes and the customer has not said which, ask; never \
choose a size for them. If a name, size or number is unclear, ask.
- When the customer has finished, call read_back and say its words exactly. Then ask if you should add the order to \
their cart.
- Call submit_order only after the customer clearly says yes to the full read-back. If they change anything, set it, \
call read_back again and ask again.
- Never say the order is in the cart until submit_order says the website added it."""

# --- a clear yes (research R3)

_YES = ("yes", "yeah", "yep", "yup", "sure", "ok", "okay", "alright", "all right", "goahead", "please do",
        "that's right", "thats right", "that is right", "correct", "addit", "do it", "ofcourse",
        "confirm", "confirmed", "absolutely", "perfect", "sounds good")
_NOT_A_YES = frozenset({
    "no", "nope", "not", "don't", "dont", "wait", "hold", "hang", "but", "change", "remove", "instead", "actually",
    "cancel", "without", "except", "more", "another", "also", "extra", "minus", "less", "make", "maybe", "hmm", "think",
    "and", "plus", "with", "too", "well", "let", "check", "second", "minute", "moment", "repeat", "again", "sorry",
    "pardon", "what", "how", "why", "which", "when", "where", "who", "total",
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "dozen", "half"})
_PHRASES = ((re.compile(r"\badd (?:it|them|that|this|the order|my order|everything)\b"), "addit"),
            (re.compile(r"\bgo ahead(?: and)?\b"), "goahead"), (re.compile(r"\bof course\b"), "ofcourse"))


def is_clear_yes(text: str) -> bool:
    """A customer's line that agrees to the read-back and asks for nothing else: it starts with a yes, has no question,
    and has no word that changes, doubts or takes back the order ("yes, but change one" and "hmm, maybe" are not)."""
    line = text.strip().lower().replace("\u2019", "'")
    if not line or "?" in line or re.search(r"\d", line):
        return False
    for phrase, token in _PHRASES:
        line = phrase.sub(token, line)
    words = re.findall(r"[a-z']+", line)
    joined = " ".join(words)
    if not any(joined == y or joined.startswith(y + " ") for y in _YES):
        return False
    return not any(w in _NOT_A_YES or w == "add" for w in words)


# --- the capability


def _money(amount: Decimal, currency: str) -> str:
    return f"{amount.normalize():f} {currency}"


class OrderingCapability:
    name = "ordering"
    enforces = ENFORCES

    def __init__(self, catalogue: Catalogue, limits: Limits, connector: OrderConnector, *,
                 new_id: Callable[[], str] = lambda: uuid.uuid4().hex, answer_secs: float | None = None) -> None:
        self.catalogue = catalogue
        self.limits = limits
        self.connector = connector
        self._new_id = new_id
        self._answer_secs = limits.cart_answer_seconds if answer_secs is None else answer_secs
        self._lines: dict[tuple[str, str | None], int] = {}
        self.state: State = "open"
        self.answer: SubmitResult | None = None  # the website's last answer
        self._version = 0  # every change counts up
        self.read_back_text = ""
        self._read_back_version: int | None = None  # the order the last read_back gave words for
        self._said_since = ""  # what the customer has heard since that read_back
        self._heard_in_full = False
        self._yes = False
        self._order_id: str | None = None
        self._id_version: int | None = None

    # --- words and tools

    def instructions(self) -> str:
        return INSTRUCTIONS

    def tool_specs(self) -> tuple[ToolSpec, ...]:
        return TOOL_SPECS

    async def dispatch(self, tool: str, arguments: Mapping | None) -> ToolOutcome:
        arguments = arguments or {}
        if tool == SET_ITEM:
            return self._set_item(arguments)
        if tool == READ_BACK:
            return self._read_back()
        if tool == SUBMIT_ORDER:
            return await self._submit()
        return ToolOutcome(False, f"{tool} is not an {self.name} tool.")

    # --- the order

    @property
    def order_id(self) -> str | None:
        """The id of the order last sent (or being sent)."""
        return self._order_id

    def lines(self) -> tuple[OrderLine, ...]:
        return tuple(OrderLine(item_id, size, qty) for (item_id, size), qty in self._lines.items())

    def total(self) -> Decimal:
        """The items' total, from the catalogue's prices (no fees)."""
        total = Decimal(0)
        for line in self.lines():
            item = self.catalogue.item(line.item_id)
            price = item.price_of(line.size) if item is not None else None
            total += (price or Decimal(0)) * line.quantity
        return total

    def _describe(self) -> str:
        parts = []
        for line in self.lines():
            item = self.catalogue.item(line.item_id)
            name = item.name if item is not None else line.item_id
            parts.append(f"{line.quantity} {line.size + ' ' if line.size else ''}{name}")
        if not parts:
            return "nothing"
        return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]

    def _finished(self) -> ToolOutcome | None:
        if self.state == "sending":
            return ToolOutcome(False, "The order is being sent to the cart now. Wait for the website's answer.")
        if self.state == "added":
            return ToolOutcome(False, "The order is already in the cart. Any change is made in the cart on the website.")
        if self.state == "unknown":
            return ToolOutcome(False, "The order was sent and the website did not confirm it. It is not sent again: ask "
                                      "the customer to look at their cart on the website.")
        return None

    def _item(self, name: str) -> Item | ToolOutcome:
        found = self.catalogue.item(name.strip())
        if found is not None:
            return found
        matches = self.catalogue.find(name)
        if not matches:
            return ToolOutcome(False, f"{name!r} is not on the menu. Tell the customer; look up similar items with "
                                      "find_item if they want one.")
        if len(matches) > 1:
            names = ", ".join(f"{i.name} (id {i.id})" for i in matches)
            return ToolOutcome(False, f"{name!r} could be several items: {names}. Ask the customer which one.")
        return matches[0]

    def _set_item(self, arguments: Mapping) -> ToolOutcome:
        if (refused := self._finished()) is not None:
            return refused
        name = arguments.get("item")
        if not isinstance(name, str) or not name.strip():
            return ToolOutcome(False, "set_item needs the item: its id from find_item.")
        item = self._item(name)
        if isinstance(item, ToolOutcome):
            return item
        quantity = arguments.get("quantity")
        if isinstance(quantity, float) and quantity.is_integer():
            quantity = int(quantity)
        if isinstance(quantity, bool) or not isinstance(quantity, int):
            return ToolOutcome(False, "The quantity must be a whole number: how many in all, 0 to remove.")
        if quantity < 0:
            return ToolOutcome(False, "The quantity must be 0 or more (0 removes the item).")
        limit = self.limits.max_quantity_per_item
        if quantity > limit:
            return ToolOutcome(False, f"At most {limit} of one item can be ordered here. For a larger order, tell the "
                                      "customer to contact the shop directly.")
        size = arguments.get("size")
        size = size.strip().lower() if isinstance(size, str) and size.strip() else None
        if item.sizes is None and size is not None:
            return ToolOutcome(False, f"{item.name} has no sizes. Set it again without a size.")
        if item.sizes is not None:
            choices = list(item.sizes)
            spoken = ", ".join(choices[:-1]) + " or " + choices[-1] if len(choices) > 1 else choices[0]
            if size is None:
                return ToolOutcome(False, f"{item.name} comes in {spoken}. Ask the customer which size; never choose "
                                          "one for them.")
            if size not in item.sizes:
                return ToolOutcome(False, f"{item.name} comes in {spoken}, not {size!r}. Ask the customer which.")
        key = (item.id, size)
        if quantity == 0:
            self._lines.pop(key, None)
        else:
            self._lines[key] = quantity
        self._changed()
        what = f"{quantity} {size + ' ' if size else ''}{item.name}" if quantity else f"no {item.name}"
        return ToolOutcome(True, f"Set: {what}. The order now: {self._describe()}.")

    def _changed(self) -> None:
        self._version += 1
        self.state = "open"
        self._heard_in_full = self._yes = False

    def _read_back(self) -> ToolOutcome:
        if (refused := self._finished()) is not None:
            return refused
        if not self._lines:
            return ToolOutcome(False, "The order is empty: nothing to read back. Ask what the customer would like.")
        currency = self.catalogue.currency
        text = f"That's {self._describe()}: {_money(self.total(), currency)}"
        delivery = self.catalogue.fees.delivery
        text += f", plus {_money(delivery, currency)} delivery." if delivery else "."
        self.read_back_text = text
        self._read_back_version = self._version
        self._said_since = ""
        self._heard_in_full = self._yes = False
        message = f'Say exactly: "{text}" Then ask if you should add it to their cart.'
        minimum = self.catalogue.minimum_order
        if self.total() < minimum:
            message += (f" The food is below the minimum order of {_money(minimum, currency)}: say so first; the "
                        "website makes the final check.")
        return ToolOutcome(True, message)

    async def _submit(self) -> ToolOutcome:
        if (refused := self._finished()) is not None:
            return refused
        if not self._lines:
            return ToolOutcome(False, "The order is empty: nothing to send.")
        if self._read_back_version != self._version:
            return ToolOutcome(False, "The order has not been read back as it is now. Call read_back, say its words, "
                                      "and ask the customer to agree.")
        if not self._heard_in_full:
            return ToolOutcome(False, "The customer has not heard the order read back in full. Say read_back's words "
                                      "again, all of them, then ask.")
        if not self._yes:
            return ToolOutcome(False, "The customer has not clearly said yes to the read-back: ask again whether to add "
                                      "it to their cart; send it only after a clear yes.")
        if self._id_version != self._version:
            self._order_id, self._id_version = self._new_id(), self._version
        order = ConfirmedOrder(self._order_id or "", self.lines())
        self.state = "sending"
        try:
            result = await asyncio.wait_for(self.connector.submit(order), self._answer_secs)
        except TimeoutError:
            result = SubmitResult.unknown(f"no answer from the website in {self._answer_secs:g} s")
        except Exception as exc:  # the page left, the connection broke: not an answer
            result = SubmitResult.unknown(f"no answer from the website ({type(exc).__name__}: {exc})")
        self.answer = result
        if result.status == "added":
            self.state = "added"
            return ToolOutcome(True, "The website added the order to the customer's cart. Tell them it is in their cart "
                                     "and they can check out on the page.")
        if result.status == "failed":
            self.state = "open"
            self._heard_in_full = self._yes = False
            self._read_back_version, self._said_since = None, ""  # it needs a new read-back before it is sent again
            return ToolOutcome(False, f"The website could not add the order: {result.reason}. Tell the customer, and do "
                                      "not say it is in the cart. They may change the order; it needs a new read-back "
                                      "and yes before it is sent again.")
        self.state = "unknown"
        return ToolOutcome(False, "The website did not confirm the order. Tell the customer you could not confirm it, "
                                  "and ask them to look at their cart before ordering again. It is not sent again.")

    # --- the conversation

    def said(self, text: str) -> None:
        """What the customer heard of the agent: once it holds every item's name and the total, the read-back has
        been heard in full."""
        if self._read_back_version != self._version or self._heard_in_full or self.state != "open":
            return
        self._said_since += " " + text
        words = normalise(self._said_since)
        names = all(normalise(i.name) <= words for i in (self.catalogue.item(line.item_id) for line in self.lines())
                    if i is not None)
        if names and self.total() in amounts_in(self._said_since):
            self._heard_in_full = True
            self.state = "read_back"

    def heard_as_yes(self, text: str) -> bool:
        """A clear yes that also names nothing of the catalogue ("yes, large" or "yes, with a drink" change the order)."""
        if not is_clear_yes(text):
            return False
        words = normalise(text)
        named = set()
        for item in self.catalogue.items():
            named |= normalise(item.name) | set().union(*(normalise(w) for w in item.also)) | normalise(item.id.replace("-", " "))
            if item.sizes is not None:
                named |= set().union(*(normalise(size) for size in item.sizes))
        return not (words & named)

    def heard(self, text: str) -> None:
        """The customer's line: after a read-back heard in full, a clear yes, or (any other line) not."""
        if self.state == "read_back":
            self._yes = self.heard_as_yes(text)
