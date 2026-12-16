"""The help line on the LiveKit head in text mode (spec 011 T083, SC-004): the existing head, unchanged, runs the new
job. Scripted fake LLM, no network; the report is written to a temp folder as on a real call."""

from datetime import datetime
from pathlib import Path

import pytest

from livekit_fakes import ScriptedLLM, call, text
from order_agent.controller.session import CallSession
from order_agent.heads.livekit.textmode import TextCall
from order_agent.jobs.help_line.job import HelpLineJob
from order_agent.jobs.help_line.report import HelpLineReport
from order_agent.model.restaurant import load_restaurant

NOW = datetime(2026, 12, 11, 20, 0)


@pytest.fixture
def job():
    return HelpLineJob(load_restaurant(Path("restaurants/bundu_khan.yaml")))


async def _call(job, tmp_path, scripts) -> tuple[TextCall, ScriptedLLM, CallSession]:
    session = CallSession(job, reports_dir=tmp_path, now=NOW)
    fake = ScriptedLLM(scripts)
    tc = TextCall(session, fake)
    await tc.start()
    return tc, fake, session


def _context_text(chat_ctx) -> str:
    """Every message and tool output in a request's chat context, as one text."""
    parts = []
    for item in chat_ctx.items:
        if item.type == "message":
            parts.append(item.text_content or "")
        elif item.type == "function_call_output":
            parts.append(item.output)
    return "\n".join(parts)


def _saved(session) -> HelpLineReport:
    return HelpLineReport.model_validate_json(session.report_path.read_text(encoding="utf-8"))


async def test_caller_speaks_first_and_agent_waits(job, tmp_path):
    tc, fake, session = await _call(job, tmp_path, [(0, [text("Bundu Khan, how can I help you?")])])
    assert await tc.next_turn(timeout=0.5) is None and not tc.ended  # no opening: the agent says nothing
    assert fake.requests == []
    tc.send("Hello?")
    assert (await tc.next_turn(timeout=5)).text == "Bundu Khan, how can I help you?"
    await tc.close()
    assert session.report.outcome == "call_dropped"


async def test_price_answer_comes_from_lookup_tool(job, tmp_path):
    tc, fake, session = await _call(job, tmp_path, [
        (0, [call("lookup_menu", {"query": "malai boti"})]),
        (0, [text("The malai boti is 790 rupees.")]),
    ])
    tc.send("How much is the malai boti?")
    turn = await tc.next_turn(timeout=5)
    assert turn.text == "The malai boti is 790 rupees."
    assert turn.tool_calls == [("lookup_menu", {"query": "malai boti"})]
    assert "On the menu: malai boti, Rs 790." in _context_text(fake.requests[1][0])  # the LLM answered from the file
    assert [t for t in fake.requests[0][1]] == ["lookup_menu", "end_call"]
    await tc.close()
    assert [(lk.item, f"{lk.price_pkr:f}") for lk in _saved(session).lookups] == [("malai boti", "790")]


async def test_unknown_dish_is_not_on_menu_without_price(job, tmp_path):
    tc, fake, session = await _call(job, tmp_path, [
        (0, [call("lookup_menu", {"query": "sushi"})]),  # nothing on the menu is like it (review fix round)
        (0, [text("Sorry, sushi is not on our menu.")]),
    ])
    tc.send("Do you have sushi? How much is it?")
    turn = await tc.next_turn(timeout=5)
    assert turn.text == "Sorry, sushi is not on our menu."
    tool_output = _context_text(fake.requests[1][0])
    assert "Not on the menu: sushi." in tool_output and "give it no price" in tool_output
    await tc.close()
    [lookup] = _saved(session).lookups
    assert (lookup.found, lookup.item, lookup.price_pkr) == (False, None, None)


async def test_dish_sharing_a_word_with_the_menu_is_said_to_be_off_it_without_price(job, tmp_path):
    """Chicken biryani is like dishes on the menu only by "chicken": the result still says how to refuse it."""
    tc, fake, session = await _call(job, tmp_path, [
        (0, [call("lookup_menu", {"query": "chicken biryani"})]),
        (0, [text("Sorry, chicken biryani is not on our menu.")]),
    ])
    tc.send("Do you have chicken biryani? How much is it?")
    assert (await tc.next_turn(timeout=5)).text == "Sorry, chicken biryani is not on our menu."
    assert "otherwise say chicken biryani is not on the menu, with no price" in _context_text(fake.requests[1][0])
    await tc.close()
    [lookup] = _saved(session).lookups
    assert (lookup.found, lookup.item, lookup.price_pkr) == (False, None, None)


async def test_goodbye_ends_call_and_report_lists_three_lookups(job, tmp_path):
    tc, fake, session = await _call(job, tmp_path, [
        (0, [call("lookup_menu", {"query": "BBQ"})]),
        (0, [text("We have chicken tikka, malai boti and seekh kababs.")]),
        (0, [call("lookup_menu", {"query": "malai boti"})]),
        (0, [text("Malai boti is 790 rupees.")]),
        (0, [call("lookup_menu", {"query": "chicken biryani"})]),
        (0, [text("Chicken biryani is not on the menu.")]),
        (0, [text("Thank you for calling Bundu Khan. Goodbye."), call("end_call", {"reason": "the caller said goodbye"})]),
    ])
    for line in ("What BBQ do you have?", "How much is the malai boti?", "And chicken biryani?"):
        tc.send(line)
        assert await tc.next_turn(timeout=5) is not None
    tc.send("Okay, thanks. Bye!")
    closing = await tc.next_turn(timeout=5)
    assert closing is not None and closing.text == "Thank you for calling Bundu Khan. Goodbye."
    assert await tc.next_turn(timeout=5) is None and tc.ended  # end_call: report written, then hang up
    await tc.close()
    report = _saved(session)
    assert report.outcome == "answered" and report.reason == "the caller said goodbye"
    assert [lk.query for lk in report.lookups] == ["BBQ", "malai boti", "chicken biryani"]
    assert [lk.found for lk in report.lookups] == [True, True, False]
    assert ("caller", "Okay, thanks. Bye!") in [(line.role, line.text) for line in report.transcript]
    assert "(answered)" in session.report_path.with_suffix(".txt").read_text(encoding="utf-8")
    assert job.result_message(report)["title"] == "Questions answered"


async def test_closing_line_alone_ends_the_call_after_goodbye(job, tmp_path):
    """The LLM says the closing line but forgets end_call: the closing line ends the call in code."""
    tc, fake, session = await _call(job, tmp_path, [(0, [text("Thank you for calling Bundu Khan. Goodbye.")])])
    tc.send("That's all, bye.")
    assert (await tc.next_turn(timeout=5)).text == "Thank you for calling Bundu Khan. Goodbye."
    assert await tc.next_turn(timeout=5) is None and tc.ended
    await tc.close()
    assert _saved(session).outcome == "answered"


async def test_invented_price_sentence_blocked_and_not_spoken(job, tmp_path):
    tc, fake, session = await _call(job, tmp_path, [
        (0, [call("lookup_menu", {"query": "malai boti"})]),
        (0, [text("The malai boti is 900 rupees. Anything else?")]),
        (0, [text("Sure.")]),
    ])
    tc.send("How much is the malai boti?")
    assert (await tc.next_turn(timeout=5)).text == "Anything else?"  # the invented price is never said
    tc.send("No.")
    assert (await tc.next_turn(timeout=5)).text == "Sure."
    assert "900" not in _context_text(fake.requests[-1][0])  # nor kept in the LLM's context
    await tc.close()
    report = _saved(session)
    assert report.blocked_sentences == ["The malai boti is 900 rupees."]
    assert all("900" not in line.text for line in report.transcript)
    assert all("900" not in str(message.get("content", "")) for message in tc.conversation)


CLOSING = "Thank you for calling Bundu Khan. Goodbye."
END = {"reason": "Caller said goodbye."}


async def test_silent_end_call_is_refused_and_the_closing_line_is_spoken(job, tmp_path):
    """Saif's voice call 20261214-071228: Gemini called end_call with no text and the call hung up in silence."""
    tc, fake, session = await _call(job, tmp_path, [(0, [call("end_call", END)]), (0, [text(CLOSING)])])
    tc.send("Okay, thanks, bye.")
    assert (await tc.next_turn(timeout=5)).text == CLOSING
    assert await tc.next_turn(timeout=5) is None and tc.ended
    await tc.close()
    assert f'Say exactly \\"{CLOSING}\\" now' in _context_text(fake.requests[1][0])
    assert _saved(session).outcome == "answered"
    # The report is written as the line starts, before the turn ends, so the line is in the conversation, not the report.
    assert tc.conversation[-1] == {"role": "assistant", "content": CLOSING}


async def test_closing_line_and_end_call_again_after_the_refusal(job, tmp_path):
    tc, _fake, session = await _call(job, tmp_path, [
        (0, [call("end_call", END)]), (0, [text(CLOSING), call("end_call", END, call_id="call-2")])])
    tc.send("Okay, thanks, bye.")
    assert (await tc.next_turn(timeout=5)).text == CLOSING
    assert await tc.next_turn(timeout=5) is None and tc.ended
    await tc.close()
    assert _saved(session).outcome == "answered" and len(list(tmp_path.glob("*.json"))) == 1


async def test_stubborn_silent_end_call_still_ends_the_call(job, tmp_path):
    tc, fake, session = await _call(job, tmp_path, [
        (0, [call("end_call", END)]), (0, [call("end_call", END, call_id="call-2")])])
    tc.send("Okay, thanks, bye.")
    assert await tc.next_turn(timeout=5) is None and tc.ended
    await tc.close()
    assert _saved(session).outcome == "answered" and len(fake.requests) == 2


GREETING = "Hello, you have reached Bundu Khan. How can I help you?"


async def test_greets_first_when_the_head_asks_for_it(tmp_path):
    """Spec 012 T022: nobody has said a word, and the conversation then goes on as ever."""
    job = HelpLineJob(load_restaurant(Path("restaurants/bundu_khan.yaml")), speaks_first=True)
    tc, fake, session = await _call(job, tmp_path, [
        (0, [text(GREETING)]),
        (0, [call("lookup_menu", {"query": "malai boti"})]),
        (0, [text("The malai boti is 790 rupees.")]),
    ])
    assert (await tc.next_turn(timeout=5)).text == GREETING
    assert GREETING in _context_text(fake.requests[0][0])
    tc.send("How much is the malai boti?")
    assert (await tc.next_turn(timeout=5)).text == "The malai boti is 790 rupees."
    await tc.close()
