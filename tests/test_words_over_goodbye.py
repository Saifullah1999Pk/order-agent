"""The caller speaks over a not_ordered goodbye (live call 20261214-073542: "Sorry, this is 650 rupees" came while the
agent was saying "I'm sorry, that is over my budget ...", and the call hung up on them)."""

import asyncio

import pytest

from livekit_audio_fakes import VoiceCall
from livekit_fakes import NOW, FakeJob, RecordingHooks, call, settle, text, written_reports
from order_agent.controller.farewell import is_farewell
from order_agent.controller.job import OnceLine
from order_agent.controller.session import CallSession
from order_agent.jobs.restaurant_order.job import RestaurantOrderJob
from order_agent.model.rules import NO_PRICES_GOODBYE, ORDER_GOODBYE

CORRECTION = "Sorry, this is, sorry, sorry, this is 650 rupees."  # the caller's real words
END = {"outcome": "not_ordered", "reason": "no clear prices"}


@pytest.mark.parametrize("line", ["Bye", "Bye bye!", "Ok thanks.", "Okay, thank you, goodbye.", "Allah Hafiz",
                                  "No problem sir, have a nice day.", "Alright, bye.", "You're welcome.", "Okay.",
                                  "Thanks for calling, bye."])
def test_a_farewell(line):
    assert is_farewell(line)


@pytest.mark.parametrize("line", [CORRECTION, "Wait, wait.", "No.", "Hello?", "No no, it is 650.", "We have mutton too.",
                                  "Bye? But the total is 650.", "Okay, what about chicken?", "Arabies.", ""])
def test_real_words(line):
    assert not is_farewell(line)


def _job(brief) -> RestaurantOrderJob:
    return RestaurantOrderJob(brief, now=NOW)


async def test_073542_the_agent_answers_the_caller_and_the_next_goodbye_ends_the_call(brief, tmp_path, monkeypatch):
    reports = written_reports(monkeypatch)
    async with VoiceCall(_job(brief), tmp_path, live_hooks=True,
                         whisper=[("For items we have chicken tikka.", 0.05), (CORRECTION, 0.4), ("No, no, wait.", 0.2)],
                         llm=[(0, [text(NO_PRICES_GOODBYE)]), (0, [text("Oh, 650 rupees, thank you.")]),
                              (0, [text(NO_PRICES_GOODBYE)]), (0, [text("Never said.")])]) as c:
        await c.caller.say(0.2)
        await c.until(lambda: c.speaker.started_at)
        await asyncio.sleep(0.15)
        await c.caller.say(0.4)
        await c.until(lambda: "Oh, 650 rupees, thank you." in c.speaker.heard)
        assert reports == [] and not c.closed
        assert ("restaurant", CORRECTION) in c.lines()
        # at most once per call: the second goodbye ends it, whatever is said over it
        await c.caller.say(0.2)
        await c.until(lambda: c.closed)
        assert [r.outcome for r in reports] == ["not_ordered"]
        assert "Never said." not in c.speaker.heard


async def test_words_at_the_very_end_of_the_goodbye_are_waited_for(brief, tmp_path, monkeypatch):
    """The goodbye has played to its end when the caller stops speaking, and Whisper still needs a moment."""
    reports = written_reports(monkeypatch)
    async with VoiceCall(_job(brief), tmp_path, live_hooks=True,
                         whisper=[("Chicken tikka.", 0.05), (CORRECTION, 0.5)],
                         llm=[(0, [text(NO_PRICES_GOODBYE)]), (0, [text("Oh, 650.")])]) as c:
        await c.caller.say(0.2)
        await c.until(lambda: c.speaker.started_at)
        await asyncio.sleep(len(NO_PRICES_GOODBYE) * 0.01 - 0.1)
        await c.caller.say(0.08)  # too short to stop the agent
        await c.until(lambda: "Oh, 650." in c.speaker.heard)
        assert reports == [] and not c.closed


@pytest.mark.parametrize("over", [None, "Ok thanks, bye."])
async def test_the_goodbye_still_ends_the_call(brief, tmp_path, monkeypatch, over):
    reports = written_reports(monkeypatch)
    async with VoiceCall(_job(brief), tmp_path, live_hooks=True, whisper=[("Chicken tikka.", 0.05), (over or "", 0.1)],
                         llm=[(0, [text(NO_PRICES_GOODBYE)]), (0, [text("Never said.")])]) as c:
        await c.caller.say(0.2)
        await c.until(lambda: c.speaker.started_at)
        if over:
            await asyncio.sleep(0.3)
            await c.caller.say(0.2)
        await c.until(lambda: c.closed)
        assert [r.outcome for r in reports] == ["not_ordered"]
        assert "Never said." not in c.speaker.heard
        if over:
            assert ("restaurant", over) in c.lines()
        else:
            assert "goodbye." in c.speaker.heard[-1]  # said in full


async def test_end_call_after_a_goodbye_in_its_own_words_is_answered_once_too(brief, tmp_path, monkeypatch):
    reports = written_reports(monkeypatch)
    requests_when_written: list[int] = []  # which end_call wrote the report: the first is cut off, the second ends
    from order_agent.controller import session as session_module

    record = session_module.write_report
    bye = text("I'm sorry, that is too late for us today, so I will not order anything. Goodbye then.")
    async with VoiceCall(_job(brief), tmp_path, live_hooks=True,
                         whisper=[("It takes two hours.", 0.05), ("No, sorry, thirty minutes.", 0.2), ("Wait, wait.", 0.2)],
                         llm=[(0, [bye, call("end_call", END)]), (0, [bye, call("end_call", END, "c2")]), (0, [])]) as c:
        # Checking "no report yet" once the second request has started raced with that request's own end_call (spec
        # 014: it lost on Linux); the request count when the report is written does not depend on timing.
        monkeypatch.setattr(session_module, "write_report",
                            lambda report, out: (requests_when_written.append(len(c.llm.requests)), record(report, out))[1])
        for heard in (1, 2):
            await c.caller.say(0.2) if heard == 1 else None
            await c.until(lambda n=heard: len(c.speaker.started_at) >= n)
            await asyncio.sleep(0.15)
            await c.caller.say(0.3)
            if heard == 1:
                await c.until(lambda: len(c.llm.requests) == 2)
        await c.until(lambda: c.closed)
        assert [r.outcome for r in reports] == ["not_ordered"]
        assert requests_when_written == [2]  # written by the second end_call, after the first was answered


async def test_an_ordered_goodbye_ends_at_once(brief, tmp_path, monkeypatch):
    reports = written_reports(monkeypatch)
    job = _job(brief)
    job.session.state = "confirmed"
    async with VoiceCall(job, tmp_path, live_hooks=True, whisper=[("Okay.", 0.05)], llm=[(0, [text(ORDER_GOODBYE)])]) as c:
        await c.caller.say(0.2)
        await c.until(lambda: reports)
        assert reports[0].outcome == "ordered"


# --- the session alone

class AnswerableJob(FakeJob):
    def answerable_goodbye(self, outcome):
        return True

    def once_lines(self):
        return (OnceLine("Goodbye now.", lambda: self.end_after_line("not_ordered", "said goodbye")),)


class PlayingHooks(RecordingHooks):
    """A head that can tell when the goodbye has been played."""

    def __init__(self):
        super().__init__()
        self.over = asyncio.Event()

    async def goodbye_over(self):
        await self.over.wait()


async def test_a_caller_who_hangs_up_during_the_goodbye_keeps_its_outcome(tmp_path, monkeypatch):
    reports = written_reports(monkeypatch)
    s = CallSession(AnswerableJob(), reports_dir=tmp_path, now=NOW, hooks=PlayingHooks())
    assert s.end_after_line("not_ordered", "said goodbye")
    await settle()
    assert reports == []
    await s.drop()
    assert [(r.outcome, r.reason) for r in reports] == [("not_ordered", "said goodbye")]


async def test_a_head_that_cannot_tell_ends_at_once(tmp_path, monkeypatch):
    """Pipecat (and text mode): unchanged."""
    reports = written_reports(monkeypatch)
    hooks = RecordingHooks()
    s = CallSession(AnswerableJob(), reports_dir=tmp_path, now=NOW, hooks=hooks)
    assert s.end_after_line("not_ordered", "said goodbye")
    await settle()
    assert len(reports) == 1 and hooks.log == [("hangup",)]


@pytest.mark.parametrize(("over", "requests"), [(CORRECTION, 3), ("Ok, bye.", 1)])
async def test_the_goodbye_line_and_end_call_in_one_step(brief, tmp_path, monkeypatch, over, requests):
    """Gemini often sends both at once. The words over it decide once, and the second goodbye is said and ends the call."""
    reports = written_reports(monkeypatch)
    both = [text(NO_PRICES_GOODBYE), call("end_call", END)]
    async with VoiceCall(_job(brief), tmp_path, live_hooks=True,
                         whisper=[("Chicken tikka.", 0.05), (over, 0.2), ("No more.", 0.05)],
                         llm=[(0, both), (0, [text("Oh, 650.")]), (0, both)]) as c:
        await c.caller.say(0.2)
        await c.until(lambda: c.speaker.started_at)
        await asyncio.sleep(0.15)
        await c.caller.say(0.3)
        if requests == 3:
            await c.until(lambda: "Oh, 650." in c.speaker.heard)
            assert reports == []
            await c.caller.say(0.2)
        await c.until(lambda: c.closed)
        assert [r.outcome for r in reports] == ["not_ordered"]
        assert len(c.speaker.heard) == (4 if requests == 3 else 1)  # cut off, the answer, the goodbye's two sentences


async def test_end_call_for_a_placed_order_is_run_whatever_is_said_over_it(brief, tmp_path, monkeypatch):
    reports = written_reports(monkeypatch)
    job = _job(brief)
    job.session.state = "confirmed"
    async with VoiceCall(job, tmp_path, live_hooks=True, whisper=[("It is confirmed.", 0.05), ("Okay sir.", 0.1)],
                         llm=[(0, [text("Wonderful, thank you so much for all your help with this today, sir."),
                                   call("end_call", {"outcome": "ordered", "reason": "order placed"})])]) as c:
        await c.caller.say(0.2)
        await c.until(lambda: c.speaker.started_at)
        await asyncio.sleep(0.15)
        await c.caller.say(0.2)
        await c.until(lambda: c.closed)
        assert [r.outcome for r in reports] == ["ordered"]


# --- review round 2

@pytest.mark.parametrize("first", ["Sorry,", "Okay, okay,"])
async def test_a_correction_with_a_pause_in_it_is_answered(brief, tmp_path, monkeypatch, first):
    """I2: "Sorry," (pause) "this is 650 rupees": the call hung up while the caller was still speaking."""
    reports = written_reports(monkeypatch)
    async with VoiceCall(_job(brief), tmp_path, live_hooks=True,
                         whisper=[("Chicken tikka.", 0.05), (first, 0.2), ("this is 650 rupees.", 0.3)],
                         llm=[(0, [text(NO_PRICES_GOODBYE)])] + [(0, [text("Oh, 650.")])] * 3) as c:
        await c.caller.say(0.2)
        await c.until(lambda: c.speaker.started_at)
        await asyncio.sleep(0.15)
        await c.caller.say(0.3)
        await asyncio.sleep(0.12)
        await c.caller.say(4.2)
        await c.until(lambda: "Oh, 650." in c.speaker.heard)
        assert reports == [] and not c.closed
        assert ("restaurant", first) in c.lines() and ("restaurant", "this is 650 rupees.") in c.lines()


def test_a_bare_sorry_is_the_start_of_a_correction():
    assert not is_farewell("Sorry,") and not is_farewell("Oh sorry sir.")
    assert is_farewell("Sorry about that, bye.")


async def test_a_farewell_from_a_caller_who_is_still_speaking_waits_for_the_rest(tmp_path, monkeypatch):
    reports = written_reports(monkeypatch)
    s = CallSession(AnswerableJob(), reports_dir=tmp_path, now=NOW, hooks=PlayingHooks())
    s.end_after_line("not_ordered", "said goodbye")
    assert s.caller_over_goodbye("Okay,", more_coming=True)  # no reply yet
    await settle()
    assert reports == []
    assert not s.caller_over_goodbye("this is 650 rupees.")  # answered: the call goes on
    await settle()
    assert reports == [] and s.goodbye_answered


# --- review round 2, I3: a goodbye line that is ending the call, and an end_call the rules would refuse

def _refuses_to_end(brief):
    """A job whose rules refuse end_call(not_ordered): the order is complete, priced and within budget, never confirmed."""
    from decimal import Decimal

    job = _job(brief)
    s = job.session
    job.said("I'd like two chicken biryani and one raita.", spoken=False)
    job.heard("Biryani is Rs 900, delivery fee is 150, no tax, no minimum order.")
    assert s.add_item("chicken biryani", 2, Decimal(900)).ok
    assert s.set_fees(Decimal(150), Decimal(0)).ok and s.set_minimum_order(Decimal(0)).ok
    assert s._gives_up_too_early()
    return job


async def test_end_call_in_the_goodbyes_step_is_accepted_without_the_rules(brief, tmp_path, monkeypatch):
    reports = written_reports(monkeypatch)
    async with VoiceCall(_refuses_to_end(brief), tmp_path, live_hooks=True, whisper=[("That is all.", 0.05)],
                         llm=[(0, [text(NO_PRICES_GOODBYE), call("end_call", END)]),
                              (0, [text("What is the total please?")])]) as c:
        await c.caller.say(0.2)
        await c.until(lambda: c.closed)
        assert c.speaker.heard == NO_PRICES_GOODBYE.replace("today. ", "today.|").split("|")
        assert [r.outcome for r in reports] == ["not_ordered"] and len(c.llm.requests) == 1


async def test_the_same_on_a_head_that_ends_at_once(brief, tmp_path, monkeypatch):
    """Text mode and Pipecat, and the second goodbye of a LiveKit call."""
    reports = written_reports(monkeypatch)
    hooks = RecordingHooks()
    s = CallSession(_refuses_to_end(brief), reports_dir=tmp_path, now=NOW, hooks=hooks)
    s.job.no_prices_goodbye_said()
    outcome = await s.perform("end_call", END)
    assert outcome.ok and not outcome.run_llm
    await settle()
    assert len(reports) == 1 and "no clear prices" in reports[0].reason


async def test_end_call_without_a_goodbye_line_still_asks_the_rules(brief, tmp_path):
    s = CallSession(_refuses_to_end(brief), reports_dir=tmp_path, now=NOW, hooks=PlayingHooks())
    assert not (await s.perform("end_call", END)).ok


async def test_after_the_caller_answered_the_goodbye_the_rules_are_asked_again(brief, tmp_path):
    s = CallSession(_refuses_to_end(brief), reports_dir=tmp_path, now=NOW, hooks=PlayingHooks())
    s.job.no_prices_goodbye_said()
    assert not s.caller_over_goodbye(CORRECTION)
    assert not (await s.perform("end_call", END)).ok


async def test_an_order_confirmed_while_the_goodbye_was_ending_the_call_ends_as_ordered(brief, tmp_path, monkeypatch):
    from decimal import Decimal

    reports = written_reports(monkeypatch)
    hooks = PlayingHooks()
    job = _refuses_to_end(brief)
    s = CallSession(job, reports_dir=tmp_path, now=NOW, hooks=hooks)
    job.no_prices_goodbye_said()
    job.heard("The total is 1950, 45 minutes.")
    job.said("House 12, Street 4, F-7/2, Islamabad, and my number is 0300-0000000.", spoken=False)
    assert (await s.perform("confirm_order", {"quoted_total_pkr": 1950, "delivery_minutes": 45})).ok
    hooks.over.set()
    await settle()
    assert reports == []  # the goodbye no longer ends it
    assert not (await s.perform("end_call", END)).ok  # not as not_ordered
    job.said("Thank you.", spoken=False)
    assert (await s.perform("end_call", {"outcome": "ordered", "reason": "placed"})).ok
    await settle()
    assert [r.outcome for r in reports] == ["ordered"]
    assert job.session.quoted_total_pkr == Decimal(1950)
