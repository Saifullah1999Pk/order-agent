"""The talk-to-order report (spec 015 FR-018): the final order, its state, the website's answer and the refused tool
calls; its text summary and the page's result card."""

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from order_agent.model.report import TranscriptLine

ORDERED = "ordered"  # the website added it to the cart
UNCONFIRMED = "unconfirmed"  # sent, and the website did not answer: the customer was asked to check the cart
NO_ORDER = "no_order"  # the customer left without one
TIME_LIMIT = "time_limit"
DROPPED = "call_dropped"
OUTCOMES = (ORDERED, UNCONFIRMED, NO_ORDER, TIME_LIMIT, DROPPED)
TITLES = {ORDERED: "Added to the cart", UNCONFIRMED: "Not confirmed: check the cart", NO_ORDER: "No order",
          TIME_LIMIT: "The call reached its time limit", DROPPED: "The call ended early"}


class ReportLine(BaseModel):
    item_id: str
    name: str
    size: str | None
    quantity: int
    toppings: list[str] = []  # their names (FR-019)
    price: Decimal  # each, with its toppings


class RefusedCall(BaseModel):
    tool: str
    arguments: dict
    message: str


class CustomerLine(BaseModel):
    role: Literal["agent", "customer"]
    text: str
    at: datetime


class TalkToOrderReport(BaseModel):
    outcome: Literal["ordered", "unconfirmed", "no_order", "time_limit", "call_dropped"]
    reason: str
    shop_id: str
    currency: str
    order: list[ReportLine]
    total: Decimal
    state: str
    order_id: str | None
    answer: dict | None  # the website's answer: {"status", "reason"}
    refused: list[RefusedCall]
    lookups: list[str]
    blocked_sentences: list[str]
    transcript: list[CustomerLine]
    started_at: datetime
    ended_at: datetime


def customer_transcript(transcript: list[TranscriptLine]) -> list[CustomerLine]:
    """The session's other side ("restaurant") is the customer on this call."""
    return [CustomerLine(role="customer" if line.role == "restaurant" else "agent", text=line.text, at=line.at)
            for line in transcript]


def _line_text(line: ReportLine) -> str:
    text = f"{line.quantity} {line.size + ' ' if line.size else ''}{line.name}"
    if line.toppings:
        names = line.toppings
        text += " with " + (names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1])
    return text


def summarise(report: TalkToOrderReport, shop_name: str) -> str:
    order = ", ".join(_line_text(line) for line in report.order) or "nothing"
    text = f"The talk-to-order call for {shop_name} ended ({report.outcome}). Order: {order}"
    if report.order:
        text += f", {report.total:f} {report.currency}"
    answer = report.answer or {}
    text += f". Cart: {answer.get('status', 'not sent')}"
    if answer.get("reason"):
        text += f" ({answer['reason']})"
    text += f". {len(report.refused)} tool call(s) refused"
    if report.blocked_sentences:
        text += f", {len(report.blocked_sentences)} sentence(s) not spoken"
    return f"{text}. Reason: {report.reason}"


def result_message(report: TalkToOrderReport, job_id: str) -> dict:
    """The LiveKit page's generic card (contracts/page-agent-messages.md)."""
    answer = report.answer or {}
    summary = [{"label": "Total", "value": f"{report.total:f} {report.currency}"},
               {"label": "Cart", "value": answer.get("status", "not sent")}]
    return {
        "type": "call_result",
        "job_id": job_id,
        "outcome": report.outcome,
        "title": TITLES[report.outcome],
        "reason": report.reason,
        "lines": [{"text": _line_text(line), "amount_pkr": f"{line.price * line.quantity:f}"} for line in report.order],
        "summary": summary,
    }
