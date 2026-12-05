"""Restaurant lines the way staff in Pakistan often say them (2026-12-04, before the Monday demo with a person
playing the restaurant). Probe: "No sir." was not a bare no; "tax nahi hai", "koi minimum order nahi hai" and
"no GST" were not read as none, so a correct set_fees/set_minimum_order 0 would be refused and re-asked.
"GST included" is deliberately NOT read as no tax: with a total, it does not say the tax is zero.
"""

from datetime import datetime
from decimal import Decimal as D

import pytest

from order_agent.model.rules import OrderSession, _bare_no, none_said_in

NOW = datetime(2026, 11, 23, 19, 30)


@pytest.mark.parametrize("line", ["No sir.", "No, sir.", "Nahi.", "Nahi sir.", "Ji nahi.", "Jee nahi, thank you.", "No madam.", "No ji."])
def test_a_polite_or_urdu_no_is_a_bare_no(line):
    assert _bare_no(line)


@pytest.mark.parametrize("line", ["No sir, 150.", "Nahi, 150 delivery.", "Sir"])
def test_a_no_with_an_amount_or_no_no_at_all_is_not(line):
    assert not _bare_no(line)


@pytest.mark.parametrize("line, what", [
    ("Jee, delivery charges are 150, tax nahi hai.", {"tax"}),
    ("Koi minimum order nahi hai.", {"minimum order"}),
    ("Delivery charges nahi hain.", {"delivery fee"}),
    ("No GST, no minimum.", {"tax", "minimum order"}),
    ("GST nahi hai sir.", {"tax"}),
])
def test_urdu_and_gst_nones_are_read(line, what):
    assert none_said_in(line) == what


@pytest.mark.parametrize("line", ["GST included.", "Total 2100 including GST.", "Tax nahi, delivery 150 extra."])
def test_included_tax_is_not_no_tax_and_an_extra_fee_is_not_no_fee(line):
    assert "tax" not in none_said_in(line) or line.startswith("Tax nahi")
    assert "delivery fee" not in none_said_in(line)


def test_no_sir_answers_the_fee_question(brief):
    s = OrderSession(brief, NOW, listen=True)
    s.agent_said("Is there any tax or minimum order?")
    s.hear("No sir.")
    assert s.set_fees(None, D("0")).ok and s.set_minimum_order(D("0")).ok


def test_gst_question_answered_no(brief):
    s = OrderSession(brief, NOW, listen=True)
    s.agent_said("Is there any GST?")
    s.hear("No.")
    assert s.set_fees(None, D("0")).ok
