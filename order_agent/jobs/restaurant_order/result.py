"""The page's result card for a restaurant call (moved from heads/voice/hooks.py, spec 011)."""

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
