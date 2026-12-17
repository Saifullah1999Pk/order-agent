"""spec 013 T002: the key terms the gateway gets are the dish names in a job's one hint string."""

from pathlib import Path

import pytest

from order_agent.heads.shared.hearing import MAX_TERM_CHARS, MAX_TERMS, hint_terms
from order_agent.jobs.help_line.job import stt_hint as help_hint
from order_agent.jobs.restaurant_order.hint import stt_hint
from order_agent.model.restaurant import load_restaurant

RESTAURANTS = Path(__file__).resolve().parents[1] / "restaurants"


def test_names_become_terms():
    assert hint_terms("Restaurant order: chicken tikka, naan.") == ["chicken tikka", "naan"]


def test_an_empty_hint_has_no_terms():
    assert hint_terms("Restaurant order.") == []
    assert hint_terms("") == []
    assert hint_terms(None) == []


def test_repeats_and_blanks_dropped_in_order():
    assert hint_terms("Restaurant order: naan, , Naan,  daal  mash ,naan.") == ["naan", "daal mash"]


@pytest.mark.parametrize("restaurant_id", sorted(p.stem for p in RESTAURANTS.glob("*.yaml")))
def test_both_jobs_hints_of_every_restaurant(restaurant_id, brief):
    restaurant = load_restaurant(RESTAURANTS / f"{restaurant_id}.yaml")
    names = restaurant.item_names()
    for hint in (stt_hint(brief, names), help_hint(restaurant)):
        terms = hint_terms(hint)
        assert terms and len(terms) <= MAX_TERMS
        assert sum(len(t) for t in terms) + 2 * (len(terms) - 1) <= MAX_TERM_CHARS
        assert all(t == t.strip() and "(" not in t and "," not in t for t in terms)
        assert terms[0] in hint


def test_at_most_100_terms():
    hint = "Restaurant order: " + ", ".join(f"dish {i}" for i in range(250)) + "."
    terms = hint_terms(hint)
    assert len(terms) == MAX_TERMS == 100 and terms[0] == "dish 0" and terms[-1] == "dish 99"


def test_at_most_1200_characters_keeping_whole_terms():
    hint = "Restaurant order: " + ", ".join(f"dish number {i:03d}" for i in range(90)) + "."
    terms = hint_terms(hint)
    assert 0 < len(terms) < 90
    assert len(", ".join(terms)) <= MAX_TERM_CHARS == 1200
    assert terms == [f"dish number {i:03d}" for i in range(len(terms))]  # a prefix, no cut-off term
