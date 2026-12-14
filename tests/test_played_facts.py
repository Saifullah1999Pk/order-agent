"""LiveKit: only what the caller could hear counts as said (live call 20261214-073014: the order was placed although
the agent's address had been generated, but cut off before it was played)."""

import asyncio
from datetime import datetime, time
from decimal import Decimal
from types import SimpleNamespace

from livekit_audio_fakes import VoiceCall
from livekit_fakes import FakeJob, RecordingHooks, ScriptedLLM, call, settle, text, written_reports
from livekit.agents import AgentSession
from order_agent.controller.session import CallSession
from order_agent.heads.livekit.agent import JobAgent
from order_agent.heads.livekit.bridge import SessionBridge
from order_agent.jobs.restaurant_order.job import RestaurantOrderJob
from order_agent.model.brief import OrderBrief

ADDRESS = "House 12, Street 4, F-7/2, Islamabad"
CALLBACK = "0300-0000000"
CONFIRM = {"quoted_total_pkr": 2500, "delivery_minutes": 45}


def menu_job(budget: str = "3000", avoid=()) -> RestaurantOrderJob:
    return RestaurantOrderJob(OrderBrief(
        customer_name="Saif", callback_number=CALLBACK, delivery_address=ADDRESS, goal="spicy dinner",
        budget_pkr=Decimal(budget), never=list(avoid), deliver_by=time(23, 0)), now=datetime(2026, 12, 14, 19, 30))


def through_the_order(job: RestaurantOrderJob) -> None:
    """Call 073014 up to the total, with the restaurant's and the agent's own lines."""
    job.said("What do you have that's spicy for dinner, and what are the prices? Also, is there a delivery fee, tax, "
             "or minimum order?", spoken=False)
    job.heard("yeah so the delivery fee is 150 rupees, the tax is 250 rupees and the minimum is 1000 rupees for spicy "
              "dishes we have chicken tikka for 650 malai boti for 790 and half chicken karahi for 1450")
    s = job.session
    assert s.set_fees(Decimal(150), Decimal(250)).ok and s.set_minimum_order(Decimal(1000)).ok
    from order_agent.model.planning import PlanLine
    assert s.plan_order([PlanLine("chicken tikka", 1, Decimal(650)), PlanLine("half chicken karahi", 1, Decimal(1450))]).ok
    job.said("I would like to order one chicken tikka and one half chicken karahi.", spoken=False)
    assert s.add_item("chicken tikka", 1, Decimal(650)).ok and s.add_item("half chicken karahi", 1, Decimal(1450)).ok


def _outputs(session) -> list[str]:
    return [i.output for i in session.history.items if i.type == "function_call_output"]


async def test_073014_an_address_cut_off_before_it_was_played_was_not_given(tmp_path, monkeypatch):
    written_reports(monkeypatch)
    job = menu_job()
    through_the_order(job)
    reply = "Could you please check the total? My address is House 12, Street 4, F-7/2, Islamabad, and my number is 0300-0000000."
    async with VoiceCall(job, tmp_path,
                         whisper=[("Yeah, so the total will be 250.", 0.05), ("2500, 2500.", 0.05), ("45 minutes.", 0.05)],
                         llm=[(0, [text(reply)]), (0, [text("And the time?")]), (0, [call("confirm_order", CONFIRM)]),
                              (0, [text("One moment.")])]) as c:
        await c.caller.say(0.2)
        await c.until(lambda: c.speaker.started_at)
        await asyncio.sleep(0.1)
        await c.caller.say(0.2)  # over the agent's first sentence
        await c.until(lambda: "And the time?" in c.speaker.heard)
        assert "House" not in " ".join(c.speaker.heard)  # the caller never heard the address
        await c.caller.say(0.2)
        await c.until(lambda: _outputs(c.session))
        assert "give the restaurant your delivery address and callback number" in _outputs(c.session)[0]
        assert job.session.state == "open"


async def test_a_sentence_that_played_counts_for_the_tool_call_after_it(tmp_path, monkeypatch):
    """The same step (the address, then confirm_order) and the next step must not be refused for it."""
    written_reports(monkeypatch)
    job = menu_job()
    through_the_order(job)
    spoken = f"My address is {ADDRESS}, and my number is {CALLBACK}."
    async with VoiceCall(job, tmp_path, whisper=[("The total is 2500, 45 minutes.", 0.05)],
                         llm=[(0, [text(spoken), call("confirm_order", CONFIRM)]), (0, [text("Great.")])]) as c:
        await c.caller.say(0.2)
        await c.until(lambda: _outputs(c.session))
        assert "Order confirmed" in _outputs(c.session)[0]


async def test_a_tool_call_whose_sentence_was_cut_off_is_not_run(tmp_path, monkeypatch):
    """The caller spoke over the sentence before the tool call: the agent decides again with the caller's words."""
    written_reports(monkeypatch)
    job = FakeJob()
    async with VoiceCall(job, tmp_path, whisper=[("It is 500.", 0.05), ("No, 600!", 0.05)],
                         llm=[(0, [text("Great, five hundred rupees it is, let me note that down for you right now."),
                                   call("set_price", {"price": 500})]),
                              (0, [call("set_price", {"price": 600}, "call-2")]), (0, [text("Noted.")])]) as c:
        await c.caller.say(0.2)
        await c.until(lambda: c.speaker.started_at)
        await c.caller.say(0.2)
        await c.until(lambda: "Noted." in c.speaker.heard)
        assert job.calls == [("set_price", {"price": 600})]


async def test_text_mode_the_address_counts_for_the_next_step_and_the_same_step(tmp_path, monkeypatch):
    written_reports(monkeypatch)
    job = menu_job()
    through_the_order(job)
    session = CallSession(job, reports_dir=tmp_path, hooks=RecordingHooks())
    fake = ScriptedLLM([
        (0, [text("Is that the total?"), call("confirm_order", CONFIRM, "c1")]),
        (0, [text(f"My address is {ADDRESS}, number {CALLBACK}."), call("confirm_order", CONFIRM, "c2")]),
        (0, [text("Great.")])])
    lk = AgentSession(llm=fake, max_tool_steps=10)
    SessionBridge(session, text_mode=True).attach(lk)
    await lk.start(JobAgent(session, acknowledge=False))
    await lk.run(user_input="The total is 2500, 45 minutes.")
    assert ["Order confirmed" in o for o in _outputs(lk)] == [False, True]
    await lk.aclose()


async def test_bridge_reports_each_sentence_of_the_played_text(tmp_path):
    job = FakeJob()
    bridge = SessionBridge(CallSession(job, reports_dir=tmp_path, hooks=RecordingHooks()))
    item = SimpleNamespace(type="message", role="assistant", text_content="Hello there. Could you please check the")
    bridge._on_item(SimpleNamespace(item=item))
    assert job.said_lines == [("Hello there.", False), ("Could you please check the", False)]
    await settle()


# --- review round 2, I1: a real LLM stream has gaps, and the sentence cutter held the last sentence over the tool call

GAP = 0.05


async def test_the_words_before_a_tool_call_are_said_before_it_runs(tmp_path, monkeypatch):
    written_reports(monkeypatch)
    job = menu_job()
    through_the_order(job)
    spoken = f"My address is {ADDRESS}, and my number is {CALLBACK}."
    async with VoiceCall(job, tmp_path, whisper=[("The total is 2500, 45 minutes.", 0.05)],
                         llm=[(0, [text(spoken), call("confirm_order", CONFIRM), GAP]), (0, [text("Great.")])]) as c:
        await c.caller.say(0.2)
        await c.until(lambda: _outputs(c.session))
        assert "Order confirmed" in _outputs(c.session)[0]


async def test_a_cut_off_tool_call_is_not_run_when_the_stream_has_a_gap(tmp_path, monkeypatch):
    written_reports(monkeypatch)
    job = FakeJob()
    said = "Great, five hundred rupees it is, let me note that down for you right now."
    async with VoiceCall(job, tmp_path, whisper=[("It is 500.", 0.05), ("No, 600!", 0.05)],
                         llm=[(0, [text(said), call("set_price", {"price": 500}), GAP]),
                              (0, [call("set_price", {"price": 600}, "call-2")]), (0, [text("Noted.")])]) as c:
        await c.caller.say(0.2)
        await c.until(lambda: c.speaker.started_at)
        await c.caller.say(0.2)
        await c.until(lambda: "Noted." in c.speaker.heard)
        assert job.calls == [("set_price", {"price": 600})]


async def test_the_held_sentence_leaves_the_node_before_the_tool_call(tmp_path):
    agent = JobAgent(CallSession(FakeJob(), reports_dir=tmp_path))
    tool = call("set_price", {"price": 500})

    async def source():
        for chunk in (text("Noted. Five hundred"), text(" it is."), tool):
            yield chunk

    out = [c async for c in agent.spoken_stream(source())]
    assert [c for c in out if isinstance(c, str)] == ["Noted.", " Five hundred it is."]
    assert [i for i, c in enumerate(out) if c is tool] == [len(out) - 1]
