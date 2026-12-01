"""Spec 004 T1: amounts_in reads every amount a line of speech could mean (domain-free)."""

from decimal import Decimal

import pytest

from order_agent.model.spoken_numbers import amounts_in

D = Decimal

CASES = [
    # digits and currency marks
    ("Rs 2700", {D(2700)}),
    ("Rs.2700", {D(2700)}),
    ("2700/-", {D(2700)}),
    ("Rs 2,700.", {D(2700)}),
    ("PKR 1,300 each,", {D(1300)}),
    ("1300.00", {D(1300)}),
    ("2.7k", {D(2700)}),
    # number words
    ("twenty-seven hundred", {D(2700)}),
    ("two thousand seven hundred", {D(2700)}),
    ("two thousand, seven hundred and fifty rupees", {D(2750)}),
    ("one hundred fifty", {D(150)}),
    ("twenty-five lakh", {D(2500000)}),
    ("2.5 lakh", {D(250000)}),
    ("one crore", {D(10000000)}),
    ("three million", {D(3000000)}),
    # spoken prices
    ("twenty-seven fifty", {D(2750)}),
    ("one fifty", {D(150)}),
    ("thirteen hundred each", {D(1300)}),
    # real lines from runs 20261128-162239 and 20261127-181447
    ("The total will be Rs 2700, including delivery which takes 45 minutes.", {D(2700), D(45)}),
    ("chicken biryani available at Rs 1150 each and raita at Rs 250", {D(1150), D(250)}),
]


@pytest.mark.parametrize("text,expected", CASES)
def test_reads(text, expected):
    assert expected <= amounts_in(text)


def test_no_numbers():
    assert amounts_in("No tax and no minimum order.") == set()


def test_no_float():
    found = amounts_in("Rs 2.7k, twenty-seven fifty, 1300.50")
    assert found and all(isinstance(x, Decimal) for x in found)


def test_decimal_amount_kept():
    assert D("1300.50") in amounts_in("1300.50 each")


def test_spoken_price_with_oh_for_zero():
    """Found by stress-testing every amount 1..10000 (2026-12-01): "eleven oh five" (1105) was never read."""
    assert Decimal(1105) in amounts_in("That's eleven oh five, please.")
    assert Decimal(2109) in amounts_in("twenty-one oh nine")


def test_oh_as_an_exclamation_is_not_a_number():
    assert amounts_in("Oh, sorry, the total is 2100.") == {Decimal(2100)}
    assert amounts_in("Oh okay, two chicken biryani.") == {Decimal(2)}
