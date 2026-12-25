"""The capability interface and what an ordering capability hands to the outside (spec 015 "The capability interface").

``Capability``: what a job needs from one business ability: its words, its tools, the checks behind them, and the
conversation's lines (``heard``: the customer's; ``said``: what the customer heard of the agent). ``enforces`` names
the package's enforced policies it checks, so a job can refuse to start when one is checked by nobody (FR-013).

``OrderConnector``: passes a confirmed order to an outside system (the website's cart) and gives its answer:
``added``, ``failed`` with a reason, or ``unknown`` (no answer, or one that was not understood): never taken as
``added`` (FR-015).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol

from order_agent.controller.tools import ToolOutcome
from order_agent.controller.toolspecs import ToolSpec

MAX_REASON = 200


class Capability(Protocol):
    name: str
    enforces: frozenset[str]

    def instructions(self) -> str: ...

    def tool_specs(self) -> tuple[ToolSpec, ...]: ...

    async def dispatch(self, tool: str, arguments: Mapping | None) -> ToolOutcome: ...

    def heard(self, text: str) -> None: ...

    def said(self, text: str) -> None: ...


@dataclass(frozen=True)
class OrderLine:
    item_id: str
    size: str | None
    quantity: int
    toppings: tuple[str, ...] = ()  # topping ids, in a fixed order (FR-019)


@dataclass(frozen=True)
class ConfirmedOrder:
    order_id: str
    lines: tuple[OrderLine, ...]

    def payload(self) -> dict:
        """What the website receives (spec "What the website receives")."""
        return {
            "order_id": self.order_id,
            "items": [{"id": line.item_id, "size": line.size, "quantity": line.quantity, "toppings": list(line.toppings)}
                      for line in self.lines],
        }


@dataclass(frozen=True)
class SubmitResult:
    status: Literal["added", "failed", "unknown"]
    reason: str = ""

    @classmethod
    def added(cls) -> SubmitResult:
        return cls("added")

    @classmethod
    def failed(cls, reason: str) -> SubmitResult:
        return cls("failed", reason[:MAX_REASON])

    @classmethod
    def unknown(cls, reason: str) -> SubmitResult:
        return cls("unknown", reason[:MAX_REASON])


class OrderConnector(Protocol):
    async def submit(self, order: ConfirmedOrder) -> SubmitResult: ...


def read_answer(text: str) -> SubmitResult:
    """The website's answer as a result: ``{"status": "added"}`` or ``{"status": "failed", "reason": ...}``; anything
    else is ``unknown``."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        data = None
    status = data.get("status") if isinstance(data, dict) else None
    if status == "added":
        return SubmitResult.added()
    if status == "failed":
        reason = data.get("reason")
        return SubmitResult.failed(reason.strip() if isinstance(reason, str) and reason.strip() else "no reason given")
    return SubmitResult.unknown(f"the website's answer was not understood: {str(text)[:80]!r}")
