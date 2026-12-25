"""A saved restaurant call report as a voiceregress call record, so a real failure can become a regression test (run by export_call.py).

The report keeps its start in the page's local time and everything else in UTC, so the caller names the timezone and a
start that does not fit the events is refused. What a report does not hold is listed in ``gaps``, never filled in.
Nothing here imports voiceregress: ``voiceregress import`` checks the result.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

GAPS = (
    "tool calls the caller cut off are not in order-agent's report",
    "end_call is not recorded as a tool call",
    "whether the model sent corrected=false or left it out is not known; it is left out here",
    "agent_inputs were supplied when exporting; the report does not hold them",
)
FLAGS = {"corrected", "price_corrected"}  # optional; the report writes False when the model left them out
ENDED = "end"  # the report's note that the call ended, by the model's end_call or by code: not a tool the model has


class ExportError(ValueError):
    pass


def _number(value: Any) -> Any:
    """The report keeps money as text ("1450"); the model sent, and is shown, numbers."""
    number = Decimal(value)
    return int(number) if number == number.to_integral_value() else float(number)


def _arguments(value: Any, key: str = "") -> Any:
    if key == "restaurant_items":  # kept as [name, quantity] pairs
        return [{"name": name, "quantity": quantity} for name, quantity in value or []]
    if key.endswith("_pkr"):
        return _number(value)
    if isinstance(value, dict):
        return {k: _arguments(v, k) for k, v in value.items() if v is not None and not (k in FLAGS and v is False)}
    if isinstance(value, list):
        return [_arguments(v) for v in value]
    return value


def _at(item: Mapping[str, Any]) -> datetime:
    if not item.get("at"):
        raise ExportError(f"an entry has no 'at' time: {str(dict(item))[:80]}")
    return datetime.fromisoformat(item["at"]).replace(tzinfo=UTC)


def export(report: Mapping[str, Any], *, call_id: str, timezone: str, agent_inputs: Mapping[str, Any],
           agent_version: str | None) -> dict[str, Any]:
    started = datetime.fromisoformat(report["started_at"]).replace(tzinfo=ZoneInfo(timezone))
    ended = datetime.fromisoformat(report["ended_at"]).replace(tzinfo=UTC)
    turns = [(_at(t), 0, t) for t in report["transcript"]]
    tools = [(_at(e), 1, e) for e in report["tool_events"] if e["tool"] != ENDED]
    entries = sorted(turns + tools, key=lambda entry: entry[:2])
    times = [at for at, _, _ in entries] + [ended]
    if min(times) < started or ended < max(times):
        raise ExportError(f"the call would start at {started} but its events run from {min(times)}: check the timezone")
    events: list[dict[str, Any]] = []

    def add(kind: str, at: datetime, **fields: Any) -> None:
        offset = round((at - started).total_seconds() * 1000)
        events.append({"type": kind, "seq": len(events) + 1, "offset_ms": offset, **fields})

    for at, is_tool, item in entries:
        if not is_tool:
            add("turn", at, speaker="caller" if item["role"] == "restaurant" else "agent", text=item["text"])
            continue
        tool_id = f"call-{len(events) + 1}"
        add("tool_call", at, id=tool_id, name=item["tool"], arguments=_arguments(item["args"]))
        # the model reads {"ok", "message"} as JSON text (heads/livekit/tools.py, tool_result)
        content = json.dumps({"ok": item["ok"], "message": item["message"]})
        add("tool_result", at, call_id=tool_id, ok=item["ok"], content=content)
    return {
        "schema_version": 1,
        "call_id": call_id,
        "source": {"framework": "livekit", "agent_name": "order-agent", "agent_version": agent_version,
                   "importer": "order_agent.evaltools.export_call"},
        "started_at": started.isoformat(),
        "ended_at": ended.isoformat(),
        "events": events,
        "agent_inputs": dict(agent_inputs),
        "outcome": {"label": report["outcome"], "reason": report["reason"]},
        "gaps": list(GAPS),
    }
