"""The help line's spoken-price guard (spec 011 T079, Decision 4): a sentence with an amount that is not in the
restaurant file is dropped (not spoken) and logged; every other sentence is kept as it is."""

from pathlib import Path

import pytest
from loguru import logger

from order_agent.jobs.help_line.guard import PriceGuard
from order_agent.model.menu_lookup import file_amounts
from order_agent.model.restaurant import load_restaurant


@pytest.fixture
def guard():
    return PriceGuard(file_amounts(load_restaurant(Path("restaurants/bundu_khan.yaml"))))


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
