"""The help line's spoken-price guard (spec 011 T079, Decision 4): a sentence with an amount that is not in the
restaurant file is dropped (not spoken) and logged; every other sentence is kept as it is."""

from pathlib import Path

import pytest
from loguru import logger

from order_agent.jobs.help_line.guard import PriceGuard
from order_agent.model.restaurant import load_restaurant


@pytest.fixture
def guard():
    return PriceGuard.for_restaurant(load_restaurant(Path("restaurants/bundu_khan.yaml")))


@pytest.fixture
def logged():
    lines: list[str] = []
    sink = logger.add(lambda m: lines.append(m.record["message"]), level="WARNING")
    yield lines
    logger.remove(sink)


@pytest.mark.parametrize("sentence", [
    "The malai boti is 790 rupees.",
    "Malai boti is Rs 790 a plate.",
    "Chicken karahi, half, is Rs 1,450.",
    "Mutton karahi half is 2400 rupees and naan is 60.",
    "The chicken tikka is six fifty.",
    "Two naans? Naan is sixty rupees each.",
])
def test_sentence_with_file_price_kept(guard, sentence):
    assert guard(sentence) == sentence
    assert guard.blocked == []


def test_sentence_with_unknown_amount_dropped_and_logged(guard, logged):
    assert guard("The malai boti is 900 rupees.") == ""
    assert guard("Two malai boti come to Rs 1,580.") == ""
    assert guard("Naan is 60 and the malai boti is 950.") == ""  # one wrong amount is enough
    assert guard.blocked == ["The malai boti is 900 rupees.", "Two malai boti come to Rs 1,580.",
                             "Naan is 60 and the malai boti is 950."]
    assert len(logged) == 3 and "900 rupees" in logged[0]


def test_fee_and_minimum_amounts_kept(guard):
    for sentence in ("Delivery is Rs 150.", "The minimum order is one thousand rupees.", "Tax is 250 rupees.",
                     "Delivery takes about forty-five minutes."):
        assert guard(sentence) == sentence
    assert guard.blocked == []


@pytest.mark.parametrize("sentence", [
    "Yes, we have malai boti.", "Sorry, chicken biryani is not on the menu.", "Anything else?",
    "We have one naan left.",
])
def test_sentence_without_amount_kept(guard, sentence):
    assert guard(sentence) == sentence
    assert guard.blocked == []


def test_spoken_number_words_checked(guard):
    assert guard("Malai boti is nine hundred rupees.") == ""
    assert guard("Malai boti is seven hundred and ninety rupees.") == "Malai boti is seven hundred and ninety rupees."
    assert guard("Malai boti is seven ninety.") == "Malai boti is seven ninety."
    assert guard("Mutton karahi is two thousand four hundred.") == "Mutton karahi is two thousand four hundred."
    assert guard("Mutton karahi is twenty-five hundred.") == ""
    assert guard.blocked == ["Malai boti is nine hundred rupees.", "Mutton karahi is twenty-five hundred."]


# --- review fix round (batch 9): each number is judged by its full reading


@pytest.mark.parametrize("sentence", [
    "That's 1.5 thousand.",  # 1500
    "It's around 2 thousand rupees.",  # 2000
    "It costs nine zero zero rupees.",  # 900, said digit by digit
    "The price is 9 0 0 rupees.",  # 900
    "It's half a thousand rupees.",  # 500
    "It's 9-hundred.",  # 900
    "It is nine fifty.",  # 950
])
def test_ungrounded_amount_judged_by_its_full_reading(guard, sentence):
    assert guard(sentence) == ""
    assert guard.blocked == [sentence]


@pytest.mark.parametrize("sentence", [
    "Malai boti is seven ninety.", "Tax is two fifty.", "Naan is six zero rupees.",
    "The minimum order is a thousand rupees.", "Malai boti is 7 9 0 rupees.",
])
def test_grounded_spoken_forms_kept(guard, sentence):
    assert guard(sentence) == sentence


@pytest.mark.parametrize("sentence", ["It is Rs 5.", "It's ten rupees.", "It is 5 PKR.", "That is rupees 8."])
def test_no_count_exemption_next_to_currency(guard, sentence):
    assert guard(sentence) == ""


def test_count_away_from_currency_still_kept(guard):
    assert guard("Two naans are 60 rupees each.") == "Two naans are 60 rupees each."


def test_delivery_minutes_only_in_a_sentence_about_minutes(guard):
    assert guard("It is 45 rupees.") == ""
    assert guard("Delivery takes about 45 minutes.") == "Delivery takes about 45 minutes."
    assert guard("Delivery takes about forty-five minutes.") == "Delivery takes about forty-five minutes."
