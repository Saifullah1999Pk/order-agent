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

from order_agent.jobs.restaurant_order.prompt import build_system_prompt
from order_agent.controller.speech import looks_like_code, spoken_text_transform
from order_agent.model.rules import OVER_BUDGET_GOODBYE, OrderSession

NOW = datetime(2026, 11, 23, 19, 30)


@pytest.fixture
def s(brief):
    return OrderSession(brief, NOW)


# FR-001 / FR-003: the over-budget refusal


def test_over_budget_refusal_forbids_asking_for_fewer(s):
    r = s.add_item("chicken biryani", 2, Decimal("1300"))
    assert not r.ok
    assert "Your brief needs 2 x chicken biryani: never ask the restaurant for fewer" in r.message


def test_over_budget_refusal_gives_the_exact_goodbye_line(s):
    """FR-004: instructions alone did not stop flash-lite bargaining down, so the refusal gives the exact line."""
    r = s.add_item("chicken biryani", 2, Decimal("1300"))
    assert f'say exactly "{OVER_BUDGET_GOODBYE}" and call end_call with outcome not_ordered' in r.message
    assert "budget" in OVER_BUDGET_GOODBYE and "unavailable" not in OVER_BUDGET_GOODBYE
    assert not looks_like_code(OVER_BUDGET_GOODBYE)


def test_over_budget_refusal_still_offers_unused_substitutes_first(s):
    r = s.add_item("chicken biryani", 2, Decimal("1300"))
    assert r.message.index("chicken karahi or chicken pulao") < r.message.index(OVER_BUDGET_GOODBYE)


def test_prompt_forbids_asking_for_fewer_without_the_goodbye_line(brief):
    """FR-004 revised: with the line in the prompt, the bot used it instead of dropping the optional raita
    (20261128-160901 and 20261128-161948 price_drop_optional). The line lives only in refusals."""
    prompt = build_system_prompt(brief)
    assert "Never ask for fewer than the quantity in your brief, even to fit the budget" in prompt
    assert OVER_BUDGET_GOODBYE not in prompt
    assert "When a tool result gives you an exact line to say, say it exactly, once" in prompt
    assert "say the reason truthfully: over your budget is not the same as unavailable" in prompt


def test_over_budget_refusal_with_droppable_optional_has_no_goodbye(s):
    assert s.add_item("chicken biryani", 2, Decimal("1100")).ok
    assert s.add_item("raita", 1, Decimal("150")).ok
    r = s.set_fees(Decimal("150"), Decimal("0"))  # 2200 + 150 + 150 = 2500, fits
    assert r.ok
    r = s.set_price("raita", Decimal("200"), price_corrected=True)  # 2550: dropping the raita makes room
    assert not r.ok
    assert "Dropping the optional item 'raita'" in r.message
    assert OVER_BUDGET_GOODBYE not in r.message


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

    src = inspect.getsource(pipeline.run_call)
    assert "LLMTextProcessor(text_transforms=[(\"*\", SpokenTextGuard(on_goodbye=controller.over_budget_goodbye_said, on_spoken=controller.agent_spoke, on_mismatch_goodbye=controller.mismatch_goodbye_said, on_order_goodbye=controller.order_goodbye_said, rewrite=controller.after_acknowledgement, on_no_prices_goodbye=controller.no_prices_goodbye_said, spoken_text=controller.job.spoken_text))])" in src  # H2 + spec 006 wiring; no doubled "Okay,"
    order = [src.index(x) for x in ("            llm,", "            llm_text,", "            tts,")]
    assert order == sorted(order)


# FR-004 regression (20261128-160901 price_drop_optional): the bot used the goodbye line straight from the
# prompt instead of dropping the optional raita. The order must be: optional items, substitutes, goodbye.


def test_prompt_orders_drop_optional_then_substitutes_then_goodbye(brief):
    prompt = build_system_prompt(brief)
    rule = prompt[prompt.index("Never ask for fewer than the quantity in your brief"):]
    rule = rule[: rule.index("\n")]
    assert rule.index("first drop optional items and ask for the new total") < rule.index("listed substitutes") < rule.index("end the call as not_ordered")
    assert "only when none of that fits" in rule


def test_total_only_over_budget_refusal_drops_optional_first(s):
    assert s.add_item("chicken biryani", 2).ok
    assert s.add_item("raita", 1).ok
    r = s.confirm_order(Decimal("2700"), 45, [("chicken biryani", 2), ("raita", 1)])
    assert not r.ok
    assert "Drop the optional item 'raita' (remove_item) and ask the restaurant for the new total" in r.message
    assert OVER_BUDGET_GOODBYE not in r.message  # the goodbye only once nothing optional is left


def test_total_only_over_budget_refusal_without_optional_goes_to_substitutes(s):
    assert s.add_item("chicken biryani", 2).ok
    r = s.confirm_order(Decimal("2750"), 45, [("chicken biryani", 2)])
    assert not r.ok
    assert "Drop the optional item" not in r.message
    assert "chicken karahi or chicken pulao" in r.message
    assert OVER_BUDGET_GOODBYE in r.message


# FR-005 (20261128-161356 price_over_budget): the goodbye line was spoken 2-3 times, once per tool round.


def _say(guard, text):
    return asyncio.run(guard(text, "sentence"))


def test_goodbye_line_is_spoken_once_per_call():
    from order_agent.jobs.restaurant_order.lines import SpokenTextGuard

    guard = SpokenTextGuard()
    first, second = "I'm sorry, that is over my budget, so I won't order today.", "Thank you, goodbye."
    assert f"{first} {second}" == OVER_BUDGET_GOODBYE
    assert _say(guard, first) == first and _say(guard, second) == second
    assert _say(guard, first).strip() == "" and _say(guard, " thank you,  GOODBYE. ").strip() == ""


def test_guard_keeps_other_repeats_and_is_per_call():
    from order_agent.jobs.restaurant_order.lines import SpokenTextGuard

    guard = SpokenTextGuard()
    line = "Could you repeat the total, please?"
    assert _say(guard, line) == line and _say(guard, line) == line  # e.g. after "pardon?"
    assert _say(guard, "Thank you, goodbye.") == "Thank you, goodbye."
    assert _say(SpokenTextGuard(), "Thank you, goodbye.") == "Thank you, goodbye."  # a new call starts fresh


def test_guard_still_drops_code_like_text():
    from order_agent.jobs.restaurant_order.lines import SpokenTextGuard

    assert _say(SpokenTextGuard(), CODE_LIKE[0]).strip() == ""


# Spec 003 fix found in spec 004's live test (20261128-172654 price_drop_optional): adding the OPTIONAL raita
# over budget offered the goodbye line; the right advice is to skip the optional item and carry on.


def test_adding_optional_item_over_budget_says_skip_it(s):
    assert s.add_item("chicken biryani", 2, Decimal("1150")).ok
    r = s.add_item("raita", 1, Decimal("250"))  # 2300 + 250 = 2550 > 2500
    assert not r.ok
    assert "'raita' is optional: skip it and carry on with the rest of your order" in r.message
    assert OVER_BUDGET_GOODBYE not in r.message


# Found in 20261130-122510 (price_drop_optional): pricing the OPTIONAL raita (already in the cart, unpriced) over
# budget offered the goodbye line, so the bot gave up instead of removing the raita and ordering the biryani.


def test_pricing_optional_item_over_budget_says_remove_it(s):
    assert s.add_item("chicken biryani", 2, Decimal("1150")).ok
    assert s.add_item("raita", 1).ok
    assert s.set_fees(Decimal("150"), Decimal("0")).ok
    r = s.set_price("raita", Decimal("250"))  # 2300 + 150 + 250 = 2700 > 2500
    assert not r.ok
    assert "'raita' is optional: remove it (remove_item) and carry on with the rest of your order" in r.message
    assert OVER_BUDGET_GOODBYE not in r.message
