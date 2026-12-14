"""Menu mode: ask the restaurant once for other options before the over-budget goodbye (live call 20261214-073952: the
avoid list was chicken, only tikka, malai boti and karahi had been offered, and the agent hung up without asking)."""

from datetime import datetime, time
from decimal import Decimal

import pytest

from livekit.agents import AgentSession
from livekit_fakes import RecordingHooks, ScriptedLLM, call, text, written_reports
from order_agent.controller.session import CallSession
from order_agent.heads.livekit.agent import JobAgent
from order_agent.heads.livekit.bridge import SessionBridge
from order_agent.jobs.restaurant_order.call import CallController
from order_agent.jobs.restaurant_order.lines import SpokenTextGuard
from order_agent.model.brief import OrderBrief
from order_agent.model.planning import PlanLine
from order_agent.model.rules import MISMATCH_GOODBYE, OVER_BUDGET_GOODBYE, OrderSession

NOW = datetime(2026, 12, 14, 19, 39)
ASK = "Do you have anything without chicken, or anything cheaper?"
FIRST, SECOND = "I'm sorry, that is over my budget, so I won't order today.", "Thank you, goodbye."


def _brief(avoid=("chicken",), **over) -> OrderBrief:
    return OrderBrief(**{"customer_name": "Saif", "callback_number": "0300-0000000", "goal": "spicy dinner",
                         "delivery_address": "House 12, Street 4, F-7/2, Islamabad", "budget_pkr": Decimal(1500),
                         "never": list(avoid), "deliver_by": time(23, 0), **over})


def _call_073952(s: OrderSession) -> None:
    """Call 073952 up to the plan, with its real lines."""
    s.agent_said("What do you have that is spicy, and what are the prices? Also, is there a delivery fee, tax, or minimum order?")
    s.hear("Yeah, the delivery fee is...")
    s.hear("So for spicy dishes we have chicken tikka for 650, malai boti for 790 and half chicken karahi for 1450.")
    s.agent_said("What about the delivery fee, tax, and minimum order?")
    s.hear("The delivery fee is 150 rupees, the tax is 250 rupees.")
    assert s.set_fees(Decimal(150), Decimal(250)).ok
    s.hear("And the minimum is 1000 rupees.")
    assert s.set_minimum_order(Decimal(1000)).ok


def _plan(s: OrderSession, quantity: int = 2):
    return s.plan_order([PlanLine("malai boti", quantity, Decimal(790))])


@pytest.fixture
def s() -> OrderSession:
    session = OrderSession(_brief(), NOW, listen=True)
    _call_073952(session)
    return session


def test_073952_the_refused_plan_says_to_ask_before_the_goodbye(s):
    refused = _plan(s)  # 1580 + 400 > 1500
    assert not refused.ok and ASK in refused.message and OVER_BUDGET_GOODBYE not in refused.message
    s.agent_said(ASK)
    s.hear("No sir, only these.")
    refused = _plan(s)
    assert OVER_BUDGET_GOODBYE in refused.message and ASK not in refused.message


def test_below_the_minimum_says_to_ask_too(s):
    assert ASK in _plan(s, 1).message  # 790 of food, minimum 1000


def test_without_avoid_words_the_question_is_plain():
    s = OrderSession(_brief(avoid=()), NOW, listen=True)
    _call_073952(s)
    assert "Do you have anything else, or anything cheaper?" in _plan(s).message


def test_end_call_is_refused_until_the_restaurant_has_answered(s):
    _plan(s)
    refused = s.end("not_ordered", "over budget")
    assert not refused.ok and ASK in refused.message
    s.agent_said(ASK)
    assert not s.end("not_ordered", "over budget").ok and s.waiting_for_options  # asked, not answered yet
    s.hear("No, that is all we have.")
    assert not s.waiting_for_options and s.end("not_ordered", "over budget").ok


def test_the_agents_own_question_counts(s):
    _plan(s)
    s.agent_said("Okay. Do you have any other spicy dishes?")
    s.hear("No.")
    assert s.end("not_ordered", "over budget").ok


def test_a_question_before_the_refused_plan_does_not_count(s):
    s.agent_said("Do you have anything else?")
    s.hear("No.")
    _plan(s)
    assert not s.end("not_ordered", "over budget").ok


def test_no_loops_new_offers_that_do_not_fit_need_no_second_question(s):
    _plan(s)
    s.agent_said(ASK)
    s.hear("We have mutton karahi for 2400.")
    refused = s.plan_order([PlanLine("mutton karahi", 1, Decimal(2400))])
    assert OVER_BUDGET_GOODBYE in refused.message
    assert s.allowed_to_say(FIRST) == FIRST


def test_no_loops_end_call_again_and_again(s):
    _plan(s)
    results = [s.end("not_ordered", "over budget").ok for _ in range(3)]
    assert results == [False, False, True]  # an agent that never asks still gets out


def test_ending_for_another_reason_is_not_held_up(s):
    assert s.plan_order([PlanLine("malai boti", 1, Decimal(790))]).ok is False
    s2 = OrderSession(_brief(), NOW, listen=True)
    s2.hear("Sorry, we are closed today.")
    assert s2.end("not_ordered", "closed").ok


def test_fixed_list_calls_keep_the_goodbye(brief):
    s = OrderSession(brief, NOW, listen=True)
    assert s.allowed_to_say(FIRST) == FIRST and s.allowed_to_say(SECOND) == SECOND


def test_the_goodbye_itself_becomes_the_question(s):
    _plan(s)
    assert [s.allowed_to_say(FIRST), s.allowed_to_say(SECOND)] == [ASK, ""]
    assert [s.allowed_to_say(FIRST), s.allowed_to_say(SECOND)] == ["", ""]  # asked: wait for the answer
    s.agent_said(ASK)
    s.hear("No, nothing.")
    assert [s.allowed_to_say(FIRST), s.allowed_to_say(SECOND)] == [FIRST, SECOND]


def test_a_question_cut_off_before_it_was_heard_is_asked_once_more_at_most(s):
    _plan(s)
    for _ in range(2):
        assert s.allowed_to_say(FIRST) == ASK
        s.agent_said("Do you")  # all the caller heard
        s.hear("Hello?")
    assert s.allowed_to_say(FIRST) == FIRST


def test_other_goodbyes_are_not_touched(s):
    _plan(s)
    for sentence in MISMATCH_GOODBYE.replace("today. ", "today.|").split("|"):
        assert s.allowed_to_say(sentence) == sentence


async def test_on_livekit_the_call_goes_on_and_then_ends(tmp_path, monkeypatch):
    """The whole turn: refused plan, goodbye and end_call in one step; then the restaurant's answer, then the goodbye."""
    from order_agent.jobs.restaurant_order.job import RestaurantOrderJob

    reports = written_reports(monkeypatch)
    job = RestaurantOrderJob(_brief(), now=NOW)
    _call_073952(job.session)
    session = CallSession(job, reports_dir=tmp_path, hooks=RecordingHooks())
    plan = {"items": [{"name": "malai boti", "quantity": 2, "unit_price_pkr": 790}]}
    goodbye = [text(OVER_BUDGET_GOODBYE), call("end_call", {"outcome": "not_ordered", "reason": "over budget"}, "c2")]
    fake = ScriptedLLM([(0, [call("plan_order", plan)]), (0, goodbye), (0, [text(OVER_BUDGET_GOODBYE)])])
    lk = AgentSession(llm=fake, max_tool_steps=10)
    SessionBridge(session, text_mode=True).attach(lk)
    await lk.start(JobAgent(session, acknowledge=False))
    await lk.run(user_input="So what would you like?")
    assert [line.text for line in session.transcript if line.role == "agent"] == [ASK]
    assert reports == [] and len(fake.requests) == 2  # it waits: no further LLM run after the refused end_call
    await lk.run(user_input="No sir, only these.")
    assert session.transcript[-1].text == OVER_BUDGET_GOODBYE and [r.outcome for r in reports] == ["not_ordered"]
    await lk.aclose()


async def test_on_pipecat_the_goodbye_is_held_too(tmp_path):
    import inspect

    from order_agent.heads.voice import pipeline

    assert "spoken_text=controller.job.spoken_text" in inspect.getsource(pipeline.run_call)
    c = CallController(_brief(), reports_dir=tmp_path, now=NOW)
    _call_073952(c.session)
    _plan(c.session)
    ended = []
    guard = SpokenTextGuard(on_goodbye=lambda: ended.append(1), on_spoken=c.agent_spoke, spoken_text=c.job.spoken_text)
    assert [await guard(t, "sentence") for t in (FIRST, SECOND)] == [ASK, ""] and ended == []
    c.session.hear("No.")
    assert [await guard(t, "sentence") for t in (FIRST, SECOND)] == [FIRST, SECOND] and ended == [1]


# --- review round 2, M3: what counts as the question, and as its answer

@pytest.mark.parametrize("question", [
    "Do you have anything cheaper?", "What else do you have?", "Do you have any other spicy dishes?",
    "Is there something without chicken?", "Do you have anything else in BBQ?", "Any other options?",
    "Do you have anything with mutton or beef?", "What other items do you have?", "Anything less expensive?",
])
def test_a_question_about_other_food_counts(s, question):
    _plan(s)
    s.agent_said(question)
    s.hear("No, only these.")
    assert s.end("not_ordered", "over budget").ok


@pytest.mark.parametrize("question", [
    "Is there anything else you need from me?", "Do you need anything else?", "Anything else you want to know?",
    "Are there any other charges?", "Is there any other fee?", "Can you deliver without tax?",
    "Do you want anything else from me?", "Is there anything else I should know?",
])
def test_other_questions_do_not(s, question):
    _plan(s)
    s.agent_said(question)
    s.hear("No.")
    assert not s.end("not_ordered", "over budget").ok


@pytest.mark.parametrize("filler", ["One moment.", "Let me check.", "Hold on please, one second.", "Hmm.", "Okay."])
def test_a_filler_does_not_answer_the_question(s, filler):
    _plan(s)
    s.agent_said(ASK)
    s.hear(filler)
    assert s.waiting_for_options and s.allowed_to_say(FIRST) == ""
    s.hear("No sir, only these.")
    assert not s.waiting_for_options and s.allowed_to_say(FIRST) == FIRST


def test_fillers_are_bounded(s):
    _plan(s)
    s.agent_said(ASK)
    for _ in range(3):
        s.hear("One moment.")
    assert not s.waiting_for_options and s.end("not_ordered", "over budget").ok


def test_a_filler_with_an_offer_in_it_is_an_answer(s):
    _plan(s)
    s.agent_said(ASK)
    s.hear("One moment, we have daal for 300.")
    assert not s.waiting_for_options
