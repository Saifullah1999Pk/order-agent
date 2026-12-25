"""What an ordering capability hands to a connector, and how a connector's answer is read (spec 015 FR-005, FR-015)."""

import pytest

from order_agent.jobs.capabilities.base import ConfirmedOrder, OrderLine, SubmitResult, read_answer


def test_the_website_receives_ids_sizes_quantities_toppings_and_one_order_id():
    # Changed test (reason): each item also carries its toppings since 2026-12-25 (FR-019), an empty list for none.
    order = ConfirmedOrder("o-1", (OrderLine("chicken-tikka", "medium", 3, ("olives",)), OrderLine("cola-500ml", None, 1)))
    assert order.payload() == {
        "order_id": "o-1",
        "items": [
            {"id": "chicken-tikka", "size": "medium", "quantity": 3, "toppings": ["olives"]},
            {"id": "cola-500ml", "size": None, "quantity": 1, "toppings": []},
        ],
    }


@pytest.mark.parametrize(
    ("answer", "status", "reason"),
    [
        ('{"status": "added"}', "added", ""),
        ('{"status": "failed", "reason": "Item unavailable"}', "failed", "Item unavailable"),
        ('{"status": "failed"}', "failed", "no reason given"),
        ('{"status": "ADDED"}', "unknown", "not understood"),
        ('{"status": "maybe"}', "unknown", "not understood"),
        ("added", "unknown", "not understood"),
        ("[]", "unknown", "not understood"),
        ("", "unknown", "not understood"),
    ],
)
def test_the_websites_answer_is_added_failed_or_unknown(answer, status, reason):
    result = read_answer(answer)
    assert result.status == status and reason in result.reason


def test_a_long_reason_is_cut():
    result = read_answer('{"status": "failed", "reason": "' + "x" * 500 + '"}')
    assert result.status == "failed" and len(result.reason) <= 200


def test_results_say_what_they_are():
    assert SubmitResult.added().status == "added"
    assert SubmitResult.unknown("no answer in 10 s") == SubmitResult("unknown", "no answer in 10 s")
