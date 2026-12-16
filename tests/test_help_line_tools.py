"""The help line's tools (spec 011 T077): lookup_menu answers from the restaurant file and records each lookup;
end_call is accepted only after the caller said goodbye and ends the call as "answered" (FR-004)."""

from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from order_agent.jobs.help_line.report import Lookup
from order_agent.jobs.help_line.tools import END_CALL_SPEC, LOOKUP_MENU_SPEC, TOOL_SPECS, HelpLineTools
from order_agent.model.restaurant import load_restaurant

AT = datetime(2026, 12, 11, 20, 5)


@pytest.fixture
def tools():
    return HelpLineTools(load_restaurant(Path("restaurants/bundu_khan.yaml")), clock=lambda: AT)


def test_lookup_menu_spec_schema():
    assert [s.name for s in TOOL_SPECS] == ["lookup_menu", "end_call"]
    assert LOOKUP_MENU_SPEC.properties == {"query": {"type": "string", "description": LOOKUP_MENU_SPEC.properties["query"]["description"]}}
    assert LOOKUP_MENU_SPEC.required == ["query"]
    assert "menu" in LOOKUP_MENU_SPEC.description.lower()
    assert END_CALL_SPEC.required == ["reason"] and END_CALL_SPEC.properties["reason"]["type"] == "string"
    assert "goodbye" in END_CALL_SPEC.description.lower()


async def test_dispatch_lookup_records_lookup(tools):
    out = await tools.dispatch("lookup_menu", {"query": "malai boti"})
    assert out.ok and out.run_llm and out.end is None
    assert "malai boti" in out.message and "790" in out.message
    missing = await tools.dispatch("lookup_menu", {"query": "chicken biryani"})
    assert missing.ok and "not on the menu" in missing.message.lower()
    section = await tools.dispatch("lookup_menu", {"query": "BBQ"})
    assert "chicken tikka" in section.message and "650" in section.message
    assert tools.lookups == [
        Lookup(query="malai boti", found=True, item="malai boti", price_pkr=Decimal("790"), at=AT),
        Lookup(query="chicken biryani", found=False, item=None, price_pkr=None, at=AT),
        Lookup(query="BBQ", found=True, item="BBQ", price_pkr=None, at=AT),
    ]


async def test_dispatch_unknown_tool_is_refusal(tools):
    out = await tools.dispatch("add_item", {"name": "naan"})
    assert not out.ok and out.message.startswith("Refused") and out.end is None
    assert tools.lookups == []


@pytest.mark.parametrize("arguments", [None, {}, {"query": 5}, {"query": "   "}, {"query": "x" * 201}, "naan", ["naan"]])
async def test_dispatch_never_raises_on_bad_args(tools, arguments):
    out = await tools.dispatch("lookup_menu", arguments)
    assert not out.ok and out.message.startswith("Refused")
    bad_end = await tools.dispatch("end_call", arguments)
    assert not bad_end.ok and bad_end.end is None
    assert tools.lookups == []


async def test_end_call_after_goodbye_sets_end_answered(tools):
    early = await tools.dispatch("end_call", {"reason": "the caller asked about the menu"})
    assert not early.ok and early.end is None and "goodbye" in early.message.lower()
    tools.heard("How much is the naan?")
    assert not (await tools.dispatch("end_call", {"reason": "done"})).ok
    tools.heard("Okay, thanks. Bye!")
    tools.closing_said = True  # the job sets it when the closing line has been spoken
    out = await tools.dispatch("end_call", {"reason": "the caller said goodbye"})
    assert out.ok and out.ended and not out.run_llm
    assert out.end == ("answered", "the caller said goodbye")
    again = await tools.dispatch("end_call", {"reason": "again"})
    assert not again.ok and again.end is None  # the call has already ended


@pytest.mark.parametrize("line", ["Goodbye.", "ok bye bye", "Thanks, that's all.", "Allah Hafiz", "Khuda hafiz!",
                                  "That is all, thank you."])
def test_goodbye_phrases(tools, line):
    tools.heard(line)
    assert tools.goodbye_heard


@pytest.mark.parametrize("line", ["Do you have biryani?", "What about the bypass road branch?", "Is that all you have?",
                                  "That's it for BBQ? What about drinks?", "Is there nothing else in BBQ?",
                                  "That's it for BBQ, what about drinks"])
def test_not_goodbye(tools, line):
    tools.heard(line)
    assert not tools.goodbye_heard


def test_goodbye_decided_from_the_latest_caller_line(tools):
    tools.heard("Okay, bye.")
    assert tools.goodbye_heard
    tools.heard("Oh wait, how much is the naan?")
    assert not tools.goodbye_heard


async def test_spelling_variant_is_no_exact_match_with_the_menus_dishes(tools):
    out = await tools.dispatch("lookup_menu", {"query": "seekh kebab"})
    assert out.ok
    assert out.message.startswith("No exact match for seekh kebab. The menu has: mutton seekh kabab, beef seekh kabab.")
    assert "If the caller meant one of these, look it up and give its price" in out.message
    assert "otherwise say seekh kebab is not on the menu" in out.message
    assert "Not on the menu" not in out.message
    assert tools.lookups[-1].found is False


async def test_nothing_similar_is_plainly_not_on_the_menu(tools):
    out = await tools.dispatch("lookup_menu", {"query": "sushi"})
    assert out.message.startswith("Not on the menu: sushi.") and "No exact match" not in out.message


# --- second fix round: Saif's first voice call on the help line (20261214-071228)


async def test_end_call_without_the_closing_line_is_refused_once_per_goodbye(tools):
    """Gemini called end_call with no words after "Okay, thanks, bye.": the call hung up in silence."""
    tools.heard("Okay, thanks, bye.")
    first = await tools.dispatch("end_call", {"reason": "Caller said goodbye."})
    assert not first.ok and first.end is None and first.run_llm and not tools.ended
    assert 'Say exactly "Thank you for calling Bundu Khan. Goodbye." now' in first.message
    second = await tools.dispatch("end_call", {"reason": "Caller said goodbye."})  # a stubborn LLM cannot loop
    assert second.ok and second.end == ("answered", "Caller said goodbye.")


async def test_a_new_goodbye_asks_for_the_closing_line_again(tools):
    tools.heard("Bye.")
    assert not (await tools.dispatch("end_call", {"reason": "bye"})).ok
    tools.heard("Oh wait, how much is the naan?")
    tools.heard("Thanks, bye.")
    again = await tools.dispatch("end_call", {"reason": "bye"})
    assert not again.ok and "Say exactly" in again.message
    assert (await tools.dispatch("end_call", {"reason": "bye"})).ok


async def test_whole_menu_gives_sections_and_dishes_without_prices(tools):
    out = await tools.dispatch("lookup_menu", {"query": "menu"})
    assert out.ok and "BBQ: chicken tikka, chicken tikka boti, " in out.message and "Drinks: mint lemonade" in out.message
    assert "Rs" not in out.message and "sections" in out.message and "offer" in out.message
    assert tools.lookups == [Lookup(query="menu", found=True, item="whole menu", price_pkr=None, at=AT)]


async def test_section_says_how_many_dishes_and_to_name_them_all(tools):
    out = await tools.dispatch("lookup_menu", {"query": "BBQ"})
    assert out.message.startswith("On the menu, BBQ has 5 dishes: chicken tikka, Rs 650; ")
    assert "Name all 5 dishes" in out.message and "Say the size" not in out.message


async def test_bracketed_size_is_to_be_said(tools):
    dish = await tools.dispatch("lookup_menu", {"query": "chicken karahi"})
    assert dish.message.startswith("On the menu: chicken karahi (half), Rs 1450.")
    assert 'Say the size: "half chicken karahi"' in dish.message
    section = await tools.dispatch("lookup_menu", {"query": "Karahi"})
    assert 'Say the size: "half chicken karahi", "half mutton karahi"' in section.message
    assert "Say the size" not in (await tools.dispatch("lookup_menu", {"query": "naan"})).message


# --- review round 2, M4 and M5

async def test_a_quality_the_menu_does_not_state_is_said_to_be_unknown(tools):
    out = await tools.dispatch("lookup_menu", {"query": "something spicy"})
    assert out.ok and "does not say" in out.message and "spicy" in out.message
    assert "do not have that information" in out.message and "not on the menu" not in out.message.lower()
    assert tools.lookups[-1].found is False and tools.lookups[-1].unknown == "spicy"
    dish = await tools.dispatch("lookup_menu", {"query": "Is the chicken karahi spicy?"})
    assert "The menu has: chicken karahi (half)" in dish.message and "does not say" in dish.message


async def test_the_card_and_summary_say_unknown_not_missing(tools):
    from order_agent.jobs.help_line.job import HelpLineJob

    job = HelpLineJob(tools.restaurant, clock=lambda: AT)
    await job.dispatch("lookup_menu", {"query": "something spicy"})
    report = job.build_report("answered", "bye", [], AT, AT)
    assert job.result_message(report)["lines"] == [{"text": "something spicy: not stated in the menu", "amount_pkr": None}]
    assert "something spicy (not stated in the menu)" in job.summary(report)
    assert "no such information" in job.instructions() or "does not have that information" in job.instructions()


@pytest.mark.parametrize("words", ["Goodbye, have a nice evening!", "Thanks for calling, bye.", "Allah Hafiz."])
async def test_a_goodbye_in_the_agents_own_words_needs_no_second_one(tools, words):
    from order_agent.jobs.help_line.job import HelpLineJob

    job = HelpLineJob(tools.restaurant, clock=lambda: AT)
    job.heard("Okay, thanks, bye.")
    job.said(words, spoken=False)
    out = await job.dispatch("end_call", {"reason": "the caller said goodbye"})
    assert out.ok and out.end == ("answered", "the caller said goodbye")


@pytest.mark.parametrize("words", ["You're welcome.", "Is there anything else before we say goodbye?"])
async def test_words_that_are_no_goodbye_still_need_the_closing_line(tools, words):
    from order_agent.jobs.help_line.job import HelpLineJob

    job = HelpLineJob(tools.restaurant, clock=lambda: AT)
    job.said("Goodbye!", spoken=False)  # before the caller's goodbye: does not count
    job.heard("Okay, thanks, bye.")
    job.said(words, spoken=False)
    assert not (await job.dispatch("end_call", {"reason": "bye"})).ok


async def test_on_livekit_the_agents_own_goodbye_and_end_call_in_one_step_end_the_call(tools, tmp_path):
    from livekit.agents import AgentSession

    from livekit_fakes import RecordingHooks, ScriptedLLM, call, settle, text
    from order_agent.controller.session import CallSession
    from order_agent.heads.livekit.agent import JobAgent
    from order_agent.heads.livekit.bridge import SessionBridge
    from order_agent.jobs.help_line.job import HelpLineJob

    session = CallSession(HelpLineJob(tools.restaurant, clock=lambda: AT), reports_dir=tmp_path, hooks=RecordingHooks())
    lk = AgentSession(llm=ScriptedLLM([(0, [text("You're welcome, goodbye!"), call("end_call", {"reason": "bye"})]),
                                       (0, [text("Thank you for calling Bundu Khan. Goodbye.")])]))
    SessionBridge(session, text_mode=True).attach(lk)
    await lk.start(JobAgent(session, acknowledge=False))
    await lk.run(user_input="Okay, thanks, bye.")
    await settle()
    assert [line.text for line in session.transcript if line.role == "agent"] == ["You're welcome, goodbye!"]
    assert session.report.outcome == "answered"
    await lk.aclose()
