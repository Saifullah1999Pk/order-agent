"""Phone numbers are spoken digit by digit (audio run 20261130-134155).

The bot's text "0300-0000000" was read by the TTS as one huge number; the restaurant heard
"3,000,000,000,000". Amounts such as "2,250" or "Rs 2700" must stay as they are.
"""

import asyncio

import pytest

from order_agent.controller.speech import speak_phone_numbers
from order_agent.jobs.restaurant_order.lines import SpokenTextGuard


def test_phone_number_is_spelled_digit_by_digit():
    assert speak_phone_numbers("My number is 0300-0000000.") == "My number is 0 3 0 0, 0 0 0 0 0 0 0."


@pytest.mark.parametrize("text", ["The total is Rs 2,250.", "Rs 2700 including delivery", "45 minutes", "Street 4, F-7/2", "2,500,000 rupees"])
def test_amounts_and_addresses_are_left_alone(text):
    assert speak_phone_numbers(text) == text


def test_plus_and_spaces_are_handled():
    assert speak_phone_numbers("call +92 300 1234567") == "call +9 2, 3 0 0, 1 2 3 4 5 6 7"


def test_guard_speaks_digits_and_still_reports_the_callback():
    spoken = []
    guard = SpokenTextGuard(on_spoken=spoken.append)
    out = asyncio.run(guard("My callback number is 0300-0000000.", "sentence"))
    assert out == "My callback number is 0 3 0 0, 0 0 0 0 0 0 0."
    assert spoken == [out]  # the digits are still all there for spec 006's check
