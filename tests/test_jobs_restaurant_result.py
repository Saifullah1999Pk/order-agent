"""The restaurant job's result card for the LiveKit page (contracts/page-agent-messages.md, data-model.md
`Job.result_message`), and the Pipecat page's card, which stays exactly as it is."""
from datetime import datetime
from decimal import Decimal

from order_agent.jobs.restaurant_order.job import RestaurantOrderJob
from order_agent.model.report import CallReport

CONTRACT_KEYS = {"type", "job_id", "outcome", "title", "reason", "lines", "summary"}


def _report(**over) -> CallReport:
    data = dict(
        outcome="ordered",
        reason="order placed",
        items=[
            {"name": "chicken tikka", "line_item": "chicken tikka", "quantity": 2, "unit_price_pkr": Decimal("650")},
            {"name": "naan", "line_item": "naan", "quantity": 4, "unit_price_pkr": "60"},
            {"name": "raita", "line_item": "raita", "quantity": 1, "unit_price_pkr": None},
        ],
        delivery_fee_pkr=Decimal("150"),
        tax_pkr=Decimal("0"),
        cart_total_pkr=None,
        quoted_total_pkr=Decimal("1840.50"),
        delivery_eta=datetime(2026, 12, 9, 21, 5),
        tool_events=[],
        transcript=[],
        started_at=datetime(2026, 12, 9, 20, 0),
        ended_at=datetime(2026, 12, 9, 20, 4),
    )
    data.update(over)
    return CallReport(**data)


def _amounts(message: dict) -> list:
    return [line["amount_pkr"] for line in message["lines"]]


def test_result_message_matches_page_agent_contract(brief):
    from order_agent.jobs.restaurant_order.result import result_message

    message = result_message(_report())
    assert set(message) == CONTRACT_KEYS
    assert message == {
        "type": "call_result",
        "job_id": "restaurant_order",
        "outcome": "ordered",
        "title": "Order placed",
        "reason": "order placed",
        "lines": [
            {"text": "2 x chicken tikka", "amount_pkr": "1300"},
            {"text": "4 x naan", "amount_pkr": "240"},
            {"text": "1 x raita", "amount_pkr": None},  # the price was never heard: no amount, not a guess
        ],
        "summary": [{"label": "Total", "value": "Rs 1,840.5"}, {"label": "Delivery by", "value": "21:05"}],
    }
    assert all(isinstance(a, str) for a in _amounts(message) if a is not None)
    assert all(isinstance(entry["value"], str) for entry in message["summary"])
    # the job hands the page this card; the total falls back to the cart's own when none was confirmed
    job_card = RestaurantOrderJob(brief).result_message(_report(quoted_total_pkr=None, cart_total_pkr=Decimal("1000")))
    assert job_card["job_id"] == RestaurantOrderJob.job_id
    assert job_card["summary"][0] == {"label": "Total", "value": "Rs 1,000"}
    no_total = result_message(_report(quoted_total_pkr=None, cart_total_pkr=None, delivery_eta=None))
    assert no_total["summary"] == []


def test_not_ordered_and_dropped_cards():
    from order_agent.jobs.restaurant_order.result import result_message

    # As on the Pipecat page: items and total only for a placed order; the delivery time whenever it is known.
    not_ordered = result_message(_report(outcome="not_ordered", reason="over budget", delivery_eta=None))
    assert (not_ordered["title"], not_ordered["reason"]) == ("No order placed", "over budget")
    assert (not_ordered["lines"], not_ordered["summary"]) == ([], [])
    dropped = result_message(_report(outcome="call_dropped", reason="call ended without end_call"))
    assert dropped["title"] == "The call ended early"
    assert dropped["lines"] == []
    assert dropped["summary"] == [{"label": "Delivery by", "value": "21:05"}]
    assert set(dropped) == CONTRACT_KEYS


def test_pipecat_call_result_message_unchanged():
    from order_agent.heads.voice.hooks import call_result_message
    from order_agent.jobs.restaurant_order.result import call_result_message as moved

    assert call_result_message is moved
    assert call_result_message(_report()) == {
        "type": "call_result",
        "outcome": "ordered",
        "reason": "order placed",
        "items": [
            {"name": "chicken tikka", "quantity": 2, "unit_price_pkr": "650"},
            {"name": "naan", "quantity": 4, "unit_price_pkr": "60"},
            {"name": "raita", "quantity": 1, "unit_price_pkr": None},
        ],
        "total_pkr": "1840.50",
        "delivery_eta": "21:05",
    }
