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
