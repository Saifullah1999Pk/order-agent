"""A "no tax" stands when the amount after it belongs to another item (Saif's browser call, 2026-12-06).

"There is no tax and the raita can come for 50 rupees." was not read as no tax: the 50 after it looked like the tax's
own amount ("No, the delivery fee is 150"), so set_fees was refused and the bot asked about tax three more times.
"and" starts a new part of the sentence; an amount after it belongs to that part.
"""

import pytest

from order_agent.model.rules import none_said_in


@pytest.mark.parametrize(
    "line,none",
    [
        ("There is no tax and the raita can come for 50 rupees.", {"tax"}),
        ("No tax and the raita is 50 rupees.", {"tax"}),
        ("No minimum order and biryani is 400 each.", {"minimum order"}),
        ("There's no delivery fee and the total is 900.", {"delivery fee"}),
    ],
)
def test_a_no_followed_by_and_another_item_with_an_amount_stands(line, none):
    assert none_said_in(line) == none


@pytest.mark.parametrize(
    "line,none",
    [
        ("No, the delivery fee is 150.", set()),  # the amount is the fee's own
        ("No, the minimum order is 1000 and the fee is 150.", set()),  # the amount comes before the "and"
        ("No tax, delivery fee is 150.", {"tax"}),
        ("There is no tax and no minimum order.", {"minimum order", "tax"}),
        ("No delivery fee and tax is 50.", {"delivery fee"}),
    ],
)
def test_cases_that_already_worked_are_unchanged(line, none):
    assert none_said_in(line) == none
