"""What the agent may say on a talk-to-order call (spec 015's whole-call rules), as the job's ``spoken_text`` hook.

A sentence is dropped (not spoken, not shown, kept for the report) when:
- ``menu-prices``: it has a number the package does not hold: the catalogue's prices and fees, the minimum order, the
  current order's total and subtotals, the numbers in item descriptions ("500 ml"), the opening hours, the limits; a
  small count (up to ten) is fine. The help line's price guard reads the numbers.
- ``no-discounts``: it offers a discount, a coupon or something free.
- ``tell-the-truth-about-the-cart``: it says the order is in the cart before the website has answered "added". A
  question ("Shall I add it to your cart?") is not a claim.
"""

import re
from collections.abc import Callable, Iterable
from decimal import Decimal

from loguru import logger

from order_agent.jobs.help_line.guard import PriceGuard
from order_agent.model.spoken_numbers import amounts_in
from order_agent.model.vertical import Vertical

_DISCOUNT = re.compile(r"\b(?:discount(?:s|ed)?|coupons?|vouchers?|promo(?:tion)?s?|\d+\s*(?:%|percent)\s*off|for\s+free|"
                       r"free\s+of\s+charge|on\s+the\s+house|half[\s-]+price|buy\s+one\s+get\s+one|complimentary|"
                       r"(?:a|an|get|gets|got|with|one|two)\s+free\s+\w+)", re.I)
_IN_THE_CART = re.compile(r"\b(?:added|it'?s\s+in|is\s+in|are\s+in|they'?re\s+in|now\s+in|placed|put)\b[^.?!]*\bcart\b|"
                          r"\bcart\b[^.?!]*\b(?:has|now\s+has|is\s+ready)\b", re.I)
# Not a claim that it is in the cart: a negation, or something still to happen ("once you say yes")
_NOT_A_CLAIM = re.compile(r"n't\b|\b(?:not|no|nothing|never|cannot|will|'ll|once|when|if|after|before|until|going\s+to|"
                          r"shall|should|can|could|would|ready|want)\b", re.I)


def package_amounts(shop: Vertical) -> set[Decimal]:
    """Every number the package itself holds."""
    menu, limits = shop.catalogue, shop.policies.limits
    found: set[Decimal] = {menu.fees.delivery, menu.minimum_order, Decimal(menu.delivery_minutes),
                           Decimal(limits.max_quantity_per_item), Decimal(str(limits.max_call_minutes))}
    if not menu.fees.tax_included:
        found.add(Decimal(menu.fees.tax))
    for item in menu.items():
        found |= set(item.sizes.values()) if item.sizes is not None else {item.price}
        found |= amounts_in(item.description)
    found |= {topping.price for topping in menu.toppings} | {Decimal(limits.max_toppings)}
    for moment in (menu.opening_hours.opens, menu.opening_hours.closes):
        found |= {Decimal(moment.hour), Decimal(moment.hour % 12 or 12)}
        if moment.minute:
            found.add(Decimal(moment.minute))
    return found


class SpeechGuard:
    def __init__(self, shop: Vertical, order_amounts: Callable[[], Iterable[Decimal]],
                 cart_filled: Callable[[], bool]) -> None:
        self._fixed = package_amounts(shop)
        self._minutes = (Decimal(shop.catalogue.delivery_minutes), Decimal(str(shop.policies.limits.max_call_minutes)))
        self._order_amounts = order_amounts
        self._cart_filled = cart_filled
        self.blocked: list[str] = []

    def __call__(self, sentence: str) -> str:
        reason = None
        if PriceGuard(self._fixed | set(self._order_amounts()), minutes=self._minutes).unknown_amounts(sentence):
            reason = "an amount not in the package"
        elif _DISCOUNT.search(sentence):
            reason = "a discount or something free"
        elif ("?" not in sentence and _IN_THE_CART.search(sentence) and not _NOT_A_CLAIM.search(sentence)
              and not self._cart_filled()):
            reason = "the cart before the website said it was added"
        if reason is None:
            return sentence
        logger.warning(f"Not spoken ({reason}): {sentence!r}")
        self.blocked.append(sentence)
        return ""
