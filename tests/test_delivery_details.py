"""Spec 006: in a call, the agent must have said its delivery address and callback number before confirm_order."""

import asyncio
import inspect
from datetime import datetime
from decimal import Decimal

import pytest

from order_agent.jobs.restaurant_order.call import CallController
from order_agent.jobs.restaurant_order.lines import SpokenTextGuard
from order_agent.model.rules import OrderSession

NOW = datetime(2026, 11, 23, 19, 30)
D = Decimal
ADDRESS = "House 12, Street 4, F-7/2, Islamabad"  # the conftest brief
CALLBACK = "0300-0000000"


def _ready(s):
    """A live session with everything else needed to confirm Rs 1950 (spec 004 and 005 rules met)."""
    s.hear("Biryani Rs 900, delivery Rs 150, no tax, no minimum. Total Rs 1950. Delivery takes 45 minutes.")
    assert s.add_item("chicken biryani", 2, D("900")).ok
    assert s.set_fees(D("150"), D("0")).ok
    assert s.set_minimum_order(D("0")).ok


@pytest.fixture
def s(brief):
    s = OrderSession(brief, NOW, listen=True)
    _ready(s)
    return s


def test_confirm_refused_until_address_and_callback_said(s):
    """Replay of 20261129-173117 staff_asks_details attempt 1: confirmed without giving either."""
    r = s.confirm_order(D("1950"), 45)
    assert not r.ok
    assert "delivery address and callback number" in r.message
    assert ADDRESS in r.message and CALLBACK in r.message
    assert s.state == "open"


def test_refusal_names_only_what_is_missing(s):
    s.agent_said(f"My callback number is {CALLBACK}.")
    r = s.confirm_order(D("1950"), 45)
    assert not r.ok
    assert "delivery address" in r.message and "callback number" not in r.message


def test_confirm_ok_once_both_said(s):
    s.agent_said(f"Please deliver to {ADDRESS}.")
    s.agent_said("You can call me on 0300 0000000.")  # separators ignored
    assert s.confirm_order(D("1950"), 45).ok


def test_address_match_ignores_case_and_punctuation(s):
    s.agent_said("it's house 12 street 4 in F-7/2")
    s.agent_said(f"number {CALLBACK}")
    assert s.confirm_order(D("1950"), 45).ok


def test_restaurant_repeating_the_details_does_not_count(s):
    s.hear(f"So that's {ADDRESS}, and your number is {CALLBACK}?")
    assert not s.confirm_order(D("1950"), 45).ok


def test_rule_is_off_for_a_bare_session(brief):
    bare = OrderSession(brief, NOW)
    assert bare.add_item("chicken biryani", 2).ok
    assert bare.confirm_order(D("1950"), 45).ok


def test_controller_agent_line_counts(brief, tmp_path):
    c = CallController(brief, reports_dir=tmp_path, now=NOW)
    _ready(c.session)
    c.add_line("agent", f"Deliver to {ADDRESS}, my number is {CALLBACK}.")
    assert c.session.confirm_order(D("1950"), 45).ok


def test_controller_agent_spoke_counts_without_a_transcript_line(brief, tmp_path):
    c = CallController(brief, reports_dir=tmp_path, now=NOW)
    _ready(c.session)
    c.agent_spoke(f"Deliver to {ADDRESS}, my number is {CALLBACK}.")
    assert c.transcript == []
    assert c.session.confirm_order(D("1950"), 45).ok


def test_guard_reports_spoken_sentences_but_not_dropped_ones():
    spoken = []
    guard = SpokenTextGuard(on_spoken=spoken.append)
    asyncio.run(guard(f"My number is {CALLBACK}.", "sentence"))
    asyncio.run(guard("oz.py:1: UserWarning: over budget", "sentence"))  # dropped: never said
    assert spoken == ["My number is 0 3 0 0, 0 0 0 0 0 0 0."]  # reported as spoken: phone digits are spelled out


def test_pipeline_reports_spoken_sentences_to_the_controller():
    from order_agent.heads.voice import pipeline

    src = inspect.getsource(pipeline.run_call)
    assert "on_spoken=controller.agent_spoke" in src


def test_prompt_gives_details_before_confirming(brief):
    from order_agent.jobs.restaurant_order.prompt import build_system_prompt

    assert "give them before you confirm if they have not asked" in build_system_prompt(brief)
