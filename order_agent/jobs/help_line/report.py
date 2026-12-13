"""The help line's report (spec 011 data-model.md HelpLineReport, Lookup)."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel


class Lookup(BaseModel):
    """One lookup_menu call: what was asked, whether the file has it, the dish (or section, or fee) and its price."""

    query: str
    found: bool
    item: str | None
    price_pkr: Decimal | None
    at: datetime
