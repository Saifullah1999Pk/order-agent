"""The help line's report (spec 011 data-model.md HelpLineReport, Lookup), its text summary and its page card.

"Questions asked" = the lookups plus the transcript (spec Decision 4). The transcript names the two sides "agent" and
"caller" (the session's "restaurant" side is the caller on this line).
"""

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from order_agent.model.report import TranscriptLine

ANSWERED = "answered"
DROPPED = "call_dropped"
HANDED_OVER = "handed_over"
WHOLE_MENU = "whole menu"  # Lookup.item when the caller asked what is on the menu
TITLES = {ANSWERED: "Questions answered", DROPPED: "The call ended early",
          HANDED_OVER: "Handed over to a person"}


class Lookup(BaseModel):
    """One lookup_menu call: what was asked, whether the file has it, the dish, section or fee found (a section and
    the whole menu have no price) and its price."""

    query: str
    found: bool
    item: str | None
    price_pkr: Decimal | None
    at: datetime
    unknown: str | None = None  # a quality asked about that the menu file does not state ("spicy")


class HelpLineTranscriptLine(BaseModel):
    role: Literal["agent", "caller"]
    text: str
    at: datetime


class HelpLineReport(BaseModel):
    outcome: Literal["answered", "call_dropped", "handed_over"]
    reason: str
    restaurant_id: str
    lookups: list[Lookup]
    blocked_sentences: list[str]
    transcript: list[HelpLineTranscriptLine]
    started_at: datetime
    ended_at: datetime


def caller_transcript(transcript: list[TranscriptLine]) -> list[HelpLineTranscriptLine]:
    return [HelpLineTranscriptLine(role="caller" if line.role == "restaurant" else "agent", text=line.text, at=line.at)
            for line in transcript]


def _rs(amount: Decimal) -> str:
    return f"Rs {amount:f}"


def _found_name(lookup: Lookup) -> str:
    if lookup.price_pkr is None and lookup.item != WHOLE_MENU:
        return f"{lookup.item} (menu section)"
    return str(lookup.item)


def _missing(lookup: Lookup) -> str:
    return "not stated in the menu" if lookup.unknown else "not on the menu"


def _line(lookup: Lookup) -> str:
    """One lookup as the card shows it."""
    return _found_name(lookup) if lookup.found else f"{lookup.query}: {_missing(lookup)}"


def summarise(report: HelpLineReport, restaurant_name: str) -> str:
    asked = "; ".join(
        f"{lk.query} ({_missing(lk)})" if not lk.found
        else f"{lk.item} ({_rs(lk.price_pkr)})" if lk.price_pkr is not None else _found_name(lk)
        for lk in report.lookups
    )
    how = {ANSWERED: "the caller said goodbye", HANDED_OVER: "the caller was connected with a person"}.get(
        report.outcome, "the caller hung up first")
    text = f"The help-line call for {restaurant_name} ended ({report.outcome}): {how}. "
    text += f"Looked up {len(report.lookups)} thing(s): {asked}." if report.lookups else "Nothing was looked up."
    if report.blocked_sentences:
        text += (f" {len(report.blocked_sentences)} sentence(s) with an amount not in the restaurant file were "
                 "blocked, not spoken.")
    return f"{text} Reason: {report.reason}"


def result_message(report: HelpLineReport, job_id: str) -> dict:
    """The LiveKit page's generic card (contracts/page-agent-messages.md): one line per lookup, amounts as strings."""
    summary = [{"label": "Lookups", "value": str(len(report.lookups))}]
    if report.blocked_sentences:
        summary.append({"label": "Sentences blocked", "value": str(len(report.blocked_sentences))})
    return {
        "type": "call_result",
        "job_id": job_id,
        "outcome": report.outcome,
        "title": TITLES[report.outcome],
        "reason": report.reason,
        "lines": [{"text": _line(lk), "amount_pkr": None if lk.price_pkr is None else f"{lk.price_pkr:f}"}
                  for lk in report.lookups],
        "summary": summary,
    }
