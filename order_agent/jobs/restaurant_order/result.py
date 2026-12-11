"""The page result cards for a restaurant call: the Pipecat card (moved from heads/voice/hooks.py) and the LiveKit card (spec 011)."""

from decimal import Decimal

from order_agent.model.report import CallReport


def _money(value) -> str | None:
    if value is None:
        return None
    return f"{value:f}" if isinstance(value, Decimal) else str(value)


def call_result_message(report: CallReport) -> dict:
    """The page's result card: {"type": "call_result", ...}, amounts as strings, delivery time as HH:MM.

    total_pkr is the total the restaurant confirmed, else the cart's own total, else None (unknown)."""
    total = report.quoted_total_pkr if report.quoted_total_pkr is not None else report.cart_total_pkr
    return {
        "type": "call_result",
        "outcome": report.outcome,
        "reason": report.reason,
        "items": [
            {"name": item["name"], "quantity": item["quantity"], "unit_price_pkr": _money(item.get("unit_price_pkr"))}
            for item in report.items
        ],
        "total_pkr": _money(total),
        "delivery_eta": report.delivery_eta.strftime("%H:%M") if report.delivery_eta else None,
    }


# The LiveKit page's card (contracts/page-agent-messages.md): generic, so the page needs no change for a new job.
# Titles as the Pipecat page shows them (heads/voice/page/app.js OUTCOME_TITLES).
OUTCOME_TITLES = {
    "ordered": "Order placed",
    "not_ordered": "No order placed",
    "call_dropped": "The call ended early",
}


def _rupees(value: Decimal) -> str:
    """"Rs 1,840.5" as the Pipecat page shows money: thousands separated, at most two decimals, no trailing zeros."""
    value = value.quantize(Decimal("0.01"))
    if value == value.to_integral_value():
        return f"Rs {int(value):,}"
    return f"Rs {value.normalize():,f}"


def result_message(report: CallReport, job_id: str = "restaurant_order") -> dict:
    """The LiveKit page's result card: {"type": "call_result", "job_id", "outcome", "title", "reason", "lines",
    "summary"}, every amount a string. Same data as the Pipecat card: the items and total only for a placed order
    (total: confirmed, else the cart's own), the delivery time whenever known. An item whose price was never heard
    has no amount."""
    lines, summary = [], []
    if report.outcome == "ordered":
        for item in report.items:
            unit = item.get("unit_price_pkr")
            amount = None if unit is None else _money(Decimal(str(unit)) * item["quantity"])
            lines.append({"text": f"{item['quantity']} x {item['name']}", "amount_pkr": amount})
        total = report.quoted_total_pkr if report.quoted_total_pkr is not None else report.cart_total_pkr
        if total is not None:
            summary.append({"label": "Total", "value": _rupees(Decimal(str(total)))})
    if report.delivery_eta:
        summary.append({"label": "Delivery by", "value": report.delivery_eta.strftime("%H:%M")})
    return {
        "type": "call_result",
        "job_id": job_id,
        "outcome": report.outcome,
        "title": OUTCOME_TITLES[report.outcome],
        "reason": report.reason,
        "lines": lines,
        "summary": summary,
    }
