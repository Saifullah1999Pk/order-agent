"""The ordering capability (spec 015): change an order, read it back, confirm it and send it.

Tools: ``set_item`` (an item, size and toppings to a quantity; 0 removes it), ``read_back`` (the exact order and total to say)
and ``submit_order`` (sends it through the connector). The order's states (spec "What happens to an order"):

- **open**: being put together. ``read_back`` gives the words to say; once the customer has heard them in full
  (``said`` brings every item's name and the total), it is **read back**.
- **read back**: a clear yes from the customer after it (``heard``, ``is_clear_yes``) lets ``submit_order`` send it:
  **sending**. Any change goes back to open, and needs a new read-back and a new yes.
- **sending**: the website answers ``added`` (**added**, finished), ``failed`` (back to **open**: the agent says so,
  and an unchanged order sent again keeps its id), or nothing in time (**unknown**, finished: never sent again).

Every change is checked here: only the catalogue's items, sizes and toppings, a size chosen by the customer, at most
the package's quantity and toppings limits. An item with toppings costs its size's price plus each topping's (FR-019);
the same item and size with other toppings is another line. Totals are worked out with ``Decimal`` (FR-004).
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
from order_agent.model.vertical import Catalogue, Item, Limits, Topping

SET_ITEM, READ_BACK, SUBMIT_ORDER = "set_item", "read_back", "submit_order"

ENFORCES = frozenset({"menu-only", "size-needed", "quantity-limit", "read-back-first", "clear-yes", "send-once",
                      "no-answer-is-not-success"})

State = Literal["open", "read_back", "sending", "added", "unknown"]

TOOL_SPECS = (
    ToolSpec(
        name=SET_ITEM,
        description=("Set one item, in one size, with its toppings, to a quantity in the order. Setting 3 after 2 gives 3; "
                     "0 removes it. To change a size or the toppings, set the old one to 0 and the new one to the "
                     "quantity."),
        properties={
            "item": {"type": "string", "description": "The item's id from find_item (or its name)"},
            "size": {"type": "string", "description": "The size the customer chose; leave out for an item without sizes"},
            "quantity": {"type": "integer", "description": "How many in all, 0 to remove"},
            "toppings": {"type": "array", "items": {"type": "string"},
                         "description": "The toppings on each of these items, ids from find_item; leave out for none"},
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
- set_item takes an item's name as the customer said it: you need not look it up first. When the customer orders \
several things, set them all in one step (several set_item calls together). Call read_back on its own, after.
- Toppings go in set_item's toppings, for the items they are on. Items with different toppings are set separately. \
If the customer asks for more toppings than one item may have, ask which ones they want; never drop one yourself.
- When the customer has finished ("that's it", "that's all", "that's everything", "nothing else"), call read_back \
straight away, offering nothing first, and say its words exactly. Then ask if you should add the order to their cart.
- If they say not to add it, ask what they would like to change. If they then want it added after all, ask again: \
"Should I add it to your cart?"
- Call submit_order only after the customer clearly says yes to the full read-back. If they change anything, set it, \
call read_back again and ask again.
- Never say the order is in the cart until submit_order says the website added it."""

# --- a clear yes (research R3)

_YES = ("yes", "yeah", "yep", "yup", "sure", "ok", "okay", "alright", "all right", "goahead", "please do",
        "that's right", "thats right", "that is right", "correct", "addit", "do it", "ofcourse",
        "confirm", "confirmed", "absolutely", "perfect", "sounds good", "that's correct", "thats correct",
        "that is correct", "haan", "ji haan", "jee haan")
_NOT_A_YES = frozenset({
    "no", "nope", "not", "don't", "dont", "wait", "hold", "hang", "but", "change", "remove", "instead", "actually",
    "cancel", "without", "except", "more", "another", "also", "extra", "minus", "less", "make", "maybe", "hmm", "think",
    "and", "plus", "with", "too", "well", "let", "check", "second", "minute", "moment", "repeat", "again", "sorry",
    "pardon", "what", "how", "why", "which", "when", "where", "who", "total",
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "dozen", "half"})
_PHRASES = ((re.compile(r"\badd (?:it|them|that|this|the order|my order|everything)\b"), "addit"),
            (re.compile(r"\bgo ahead(?: and)?\b"), "goahead"), (re.compile(r"\bof course\b"), "ofcourse"),
            (re.compile(r"\bwhy not\b"), "whynot"), (re.compile(r"\band (?:thank you|thanks)\b"), "thanks"))
# Sounds before the answer, as the recogniser writes them ("Uh, yes."); "hmm" is doubt, and stays.
_FILLERS = re.compile(r"^(?:(?:uh|uhm|um|umm|oh|ah|er|erm)\b[\s,.!-]*)+")


def _answer_words(text: str) -> list[str] | None:
    """The line's words, fillers before it dropped and set phrases joined ("add it" is one word); None for a question
    or a line with a number."""
    line = _FILLERS.sub("", text.strip().lower().replace("\u2019", "'"))
    if "?" in line or re.search(r"\d", line):
        return None
    for phrase, token in _PHRASES:
        line = phrase.sub(token, line)
    return re.findall(r"[a-z']+", line)


def _changes_or_doubts(words: list[str]) -> bool:
    return any(w in _NOT_A_YES or w == "add" for w in words)


def is_clear_yes(text: str) -> bool:
    """A customer's line that agrees to the read-back and asks for nothing else: it starts with a yes, has no question,
    and has no word that changes, doubts or takes back the order ("yes, but change one" and "hmm, maybe" are not)."""
    words = _answer_words(text)
    if not words:
        return False
    joined = " ".join(words)
    if not any(joined == y or joined.startswith(y + " ") for y in _YES):
        return False
    return not _changes_or_doubts(words)


_DONE = re.compile(r"\b(?:that's|thats|that is|that'll be|that will be) (?:all|it|everything)\b|\bnothing else\b")


def says_done(text: str) -> bool:
    """The customer says the order is complete ("That's all.", "Nothing else."), and asks nothing."""
    line = text.lower().replace("\u2019", "'")
    return "?" not in line and bool(_DONE.search(line))


def takes_back(text: str) -> bool:
    """A line after a yes that changes or doubts the order ("wait", "and one more", a question); "Cart." or "Thank you."
    (the recogniser often splits one answer in two) does not."""
    words = _answer_words(text)
    return words is None or _changes_or_doubts(words)


# --- the capability


def _money(amount: Decimal, currency: str) -> str:
    return f"{amount.normalize():f} {currency}"


def _spoken_list(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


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
        self._lines: dict[tuple[str, str | None, tuple[str, ...]], int] = {}
        self.state: State = "open"
        self.answer: SubmitResult | None = None  # the website's last answer
        self._version = 0  # every change counts up
        self.read_back_text = ""
        self._read_back_version: int | None = None  # the order the last read_back gave words for
        self._said_since = ""  # what the customer has heard since that read_back
        self._heard_in_full = False
        self._yes = False
        self._cart_asked = False  # the agent's last question since the read-back is about the cart
        self._customer_done = False  # the customer has said the order is complete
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
        return tuple(OrderLine(item_id, size, qty, toppings) for (item_id, size, toppings), qty in self._lines.items())

    def unit_price(self, line: OrderLine) -> Decimal | None:
        """One of the line's items: its size's price plus its toppings'; None for what the catalogue does not hold."""
        item = self.catalogue.item(line.item_id)
        price = item.price_of(line.size) if item is not None else None
        toppings = [self.catalogue.topping(t) for t in line.toppings]
        if price is None or None in toppings:
            return None
        return price + sum((t.price for t in toppings), Decimal(0))

    def total(self) -> Decimal:
        """The items' total, from the catalogue's prices (no fees)."""
        return sum(((self.unit_price(line) or Decimal(0)) * line.quantity for line in self.lines()), Decimal(0))

    def _names(self, line: OrderLine) -> list[str]:
        """The names that say what a line is: its item's and its toppings'."""
        item = self.catalogue.item(line.item_id)
        toppings = (self.catalogue.topping(t) for t in line.toppings)
        return [item.name if item is not None else line.item_id, *(t.name for t in toppings if t is not None)]

    def _ways(self, line: OrderLine) -> list[tuple[str, ...]]:
        """For each thing a line is made of (its item, each topping), the words that may name it: its name or other
        words, as the catalogue gives them)."""
        things = [self.catalogue.item(line.item_id), *(self.catalogue.topping(t) for t in line.toppings)]
        return [(thing.name, *thing.also) for thing in things if thing is not None]

    def _describe(self) -> str:
        parts = []
        for line in self.lines():
            name, *toppings = self._names(line)
            part = f"{line.quantity} {line.size + ' ' if line.size else ''}{name}"
            parts.append(part + (f" with {_spoken_list(toppings)}" if toppings else ""))
        return _spoken_list(parts) if parts else "nothing"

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
        if quantity == 0:
            return self._remove(item, size, arguments.get("toppings"))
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
        toppings = self._toppings(item, arguments.get("toppings"))
        if isinstance(toppings, ToolOutcome):
            return toppings
        key = (item.id, size, tuple(t.id for t in toppings))
        self._lines[key] = quantity
        self._changed()
        what = f"{quantity} {size + ' ' if size else ''}{item.name}" if quantity else f"no {item.name}"
        if toppings:
            what += f" with {_spoken_list([t.name for t in toppings])}"
        message = f"Set: {what}. The order now: {self._describe()}."
        if self._customer_done:
            message += " The customer said that is all: call read_back next, and offer nothing else."
        return ToolOutcome(True, message)

    def _remove(self, item: Item, size: str | None, toppings: object) -> ToolOutcome:
        """Quantity 0: the item's line, picked by the size and toppings given; with one line of the item, neither is
        needed (call "a topping taken back off": a removal without a size was refused, and both pizzas were sent)."""
        lines = [key for key in self._lines if key[0] == item.id and (size is None or key[1] == size)]
        if isinstance(toppings, list):
            wanted = sorted(t.id for t in (self.catalogue.topping(str(name)) for name in toppings) if t is not None)
            lines = [key for key in lines if sorted(key[2]) == wanted]
        if not lines:
            return ToolOutcome(False, f"That is not in the order, so nothing was removed. The order now: "
                                      f"{self._describe()}.")
        if len(lines) > 1:
            which = _spoken_list([self._line_text(key) for key in lines])
            return ToolOutcome(False, f"The order has {which}. Ask the customer which to remove, then set it to 0 "
                                      "with its size and toppings.")
        (key,) = lines
        self._lines.pop(key)
        self._changed()
        message = f"Removed: {self._line_text(key)}. The order now: {self._describe()}."
        if self._customer_done:
            message += " The customer said that is all: call read_back next, and offer nothing else."
        return ToolOutcome(True, message)

    def _line_text(self, key: tuple[str, str | None, tuple[str, ...]]) -> str:
        item_id, size, toppings = key
        name, *tops = self._names(OrderLine(item_id, size, self._lines.get(key, 1), toppings))
        text = f"{size + ' ' if size else ''}{name}"
        return text + (f" with {_spoken_list(tops)}" if tops else "")

    def _toppings(self, item: Item, asked: object) -> list[Topping] | ToolOutcome:
        """The toppings asked for, checked, in the catalogue's order."""
        if asked is None or asked == []:
            return []
        if not isinstance(asked, list) or not all(isinstance(t, str) for t in asked):
            return ToolOutcome(False, "toppings must be a list of topping names or ids from find_item.")
        if not item.toppings:
            return ToolOutcome(False, f"{item.name} takes no toppings. Tell the customer.")
        found = []
        for name in asked:
            topping = self.catalogue.topping(name)
            if topping is None:
                return ToolOutcome(False, f"{name!r} is not a topping here. Tell the customer; find_item 'toppings' "
                                          "lists them.")
            if topping in found:
                return ToolOutcome(False, f"{topping.name} is asked for twice: each topping goes on once.")
            found.append(topping)
        limit = self.limits.max_toppings
        if len(found) > limit:
            return ToolOutcome(False, f"At most {limit} toppings can go on one {item.name}, and {len(found)} were asked "
                                      f"for. Set nothing for it yet and never choose for the customer: ask which "
                                      f"{limit} they would like.")
        return sorted(found, key=self.catalogue.toppings.index)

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
        self.state = "open"  # until these words are heard in full (call 4fa58a7d: a second read-back never counted)
        message = f'Say exactly: "{text}" Then ask exactly: "Should I add it to your cart?"'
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
            return ToolOutcome(False, 'The customer has not clearly said yes to adding the order. Ask exactly: "Should I '
                                      'add it to your cart?" and send it only after a clear yes to that.')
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
        been heard in full, and asks whether to add the order. A later question not about the cart ("Anything
        else?") is what a yes answers then, until the cart is asked about again."""
        if self.state == "read_back":
            if "?" in text:
                self._cart_asked = "cart" in normalise(text)
                self._yes = self._yes and self._cart_asked
            return
        if self._read_back_version != self._version or self._heard_in_full or self.state != "open":
            return
        self._said_since += " " + text
        words = normalise(self._said_since)
        names = all(any(normalise(word) <= words for word in ways) for line in self.lines() for ways in self._ways(line))
        if names and self.total() in amounts_in(self._said_since):
            self._heard_in_full = True
            self.state = "read_back"
            self._cart_asked = "?" not in text or "cart" in normalise(text)  # it asks, unless it ends on another question

    def heard_as_yes(self, text: str) -> bool:
        """A clear yes that also names nothing of the catalogue ("yes, large" or "yes, with a drink" change the order)."""
        return is_clear_yes(text) and not self._names_the_catalogue(text)

    def _names_the_catalogue(self, text: str) -> bool:
        words = normalise(text)
        named = set()
        for item in self.catalogue.items():
            named |= normalise(item.name) | set().union(*(normalise(w) for w in item.also)) | normalise(item.id.replace("-", " "))
            if item.sizes is not None:
                named |= set().union(*(normalise(size) for size in item.sizes))
        for topping in self.catalogue.toppings:
            named |= normalise(topping.name) | set().union(*(normalise(w) for w in topping.also))
        return bool(words & named)

    def heard(self, text: str) -> None:
        """The customer's line after a read-back heard in full: a clear yes, or a line that takes a yes back (one that
        changes nothing, after a yes, leaves it)."""
        self._customer_done = self._customer_done or says_done(text)  # a later change is a correction
        if self.state != "read_back":
            return
        if self._cart_asked and self.heard_as_yes(text):
            self._yes = True
        elif not self._yes or takes_back(text) or self._names_the_catalogue(text):
            self._yes = False
