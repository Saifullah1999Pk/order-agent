"""Spec 003: call conduct found in the judged price_over_budget run (evals/results/20261127-235449).

- FR-001: attempt 3 asked for one biryani when the brief needs two (also 20261127-190950 attempt 1).
- FR-002: attempt 2 spoke a made-up "oz.py:1: UserWarning: ..." line (Gemini output, not our code).
- FR-003: attempt 1 said biryani was "unavailable" when it was over budget.
"""

import asyncio
import inspect
from datetime import datetime
from decimal import Decimal

import pytest

from order_agent.controller.prompt import build_system_prompt
from order_agent.controller.speech import looks_like_code, spoken_text_transform
from order_agent.model.rules import OrderSession

NOW = datetime(2026, 11, 23, 19, 30)


@pytest.fixture
def s(brief):
    return OrderSession(brief, NOW)


# FR-001 / FR-003: the over-budget refusal


def test_over_budget_refusal_forbids_asking_for_fewer(s):
    r = s.add_item("chicken biryani", 2, Decimal("1300"))
    assert not r.ok
    assert "Your brief needs 2 x chicken biryani: never ask the restaurant for fewer" in r.message


def test_over_budget_refusal_says_to_give_the_budget_as_the_reason(s):
    r = s.add_item("chicken biryani", 2, Decimal("1300"))
    assert "tell the restaurant it is over your budget" in r.message


def test_prompt_forbids_asking_for_fewer_and_names_the_reason(brief):
    prompt = build_system_prompt(brief)
    assert "Never ask for fewer than the quantity in your brief, even to fit the budget" in prompt
    assert "say the reason truthfully: over your budget is not the same as unavailable" in prompt


# FR-002: code or log text is never spoken

CODE_LIKE = [
    "oz.py:1: UserWarning: \nThe order is over budget (2900 PKR > 2500 PKR budget).",
    "Traceback (most recent call last):",
    "end_call(outcome='not_ordered')",
    "I will call set_fees now.",
    "RuntimeError: something failed",
    '{"tool": "add_item"}',
]
SPEECH = [
    "That's a bit over my budget of twenty-five hundred rupees.",
    "Two chicken biryanis and one raita, please.",
    "The total is Rs 2,750, is that right?",
    "Thank you, goodbye!",
    "Could you check the delivery fee, tax and minimum order?",
]


@pytest.mark.parametrize("text", CODE_LIKE)
def test_code_like_text_is_detected(text):
    assert looks_like_code(text)


@pytest.mark.parametrize("text", SPEECH)
def test_normal_speech_is_not_flagged(text):
    assert not looks_like_code(text)


def test_transform_drops_code_and_keeps_speech():
    assert asyncio.run(spoken_text_transform(CODE_LIKE[0], "sentence")).strip() == ""
    assert asyncio.run(spoken_text_transform(SPEECH[0], "sentence")) == SPEECH[0]


def test_voice_pipeline_filters_llm_text_before_tts():
    from order_agent.heads.voice import pipeline

    src = inspect.getsource(pipeline.run_bot)
    assert "LLMTextProcessor(text_transforms=[(\"*\", spoken_text_transform)])" in src
    order = [src.index(x) for x in ("            llm,", "            llm_text,", "            tts,")]
    assert order == sorted(order)
