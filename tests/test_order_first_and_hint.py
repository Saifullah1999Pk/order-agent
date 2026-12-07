"""Saif's browser call (2026-12-06 19:28): two fixes.

1. He opened by listing items and prices; the bot recorded its 2 x chicken biryani, then asked "Could I also get one
   raita?" without ever saying it wanted the biryani. The add_item result held two reminders ("tell the restaurant
   you want 2 x chicken biryani" and "your brief also wants 1 x raita ... ask for it too") and the model followed
   only the second. Until the order has been said, the result now gives one exact line with the whole order.
2. Whisper small heard "chicken karahi for 1400 and chicken pulao for 400" as "you can cry for 1400 and you can pull
   out for 400". With the brief's item names as its initial prompt, it heard them right on all of his recordings
   (no hint words leaked into short lines); a line that comes back as nothing but hint words is dropped anyway.
"""

import asyncio
from datetime import datetime
from decimal import Decimal as D

import pytest
from pipecat.frames.frames import TranscriptionFrame
from pipecat.services.whisper.stt import WhisperSTTService

from order_agent.config import Settings
from order_agent.heads.voice.fast_stt import build_stt, echoes_hint, stt_hint
from order_agent.model.rules import OrderSession

NOW = datetime(2026, 11, 23, 19, 30)
ORDER_LINE = "I'd like two chicken biryani and one raita for delivery, please."


def _opened(brief):
    s = OrderSession(brief, NOW, listen=True)
    s.agent_said("Hello, I would like to place a delivery order, please.")
    s.hear("Sure, you can have chicken karahi for 1400 and chicken pulao for 400.")
    return s


def test_an_item_recorded_before_the_order_was_said_gets_the_whole_order_line(brief):
    r = _opened(brief).add_item("chicken biryani", 2)
    assert r.ok and f'say exactly "{ORDER_LINE}"' in r.message
    assert "ask for it too" not in r.message  # one instruction, not two competing ones


def test_once_the_order_was_said_the_line_is_not_given(brief):
    s = _opened(brief)
    s.agent_said("I'd like two chicken biryani and one raita for delivery, please.")
    assert "say exactly" not in s.add_item("chicken biryani", 2).message


def test_a_sold_out_item_is_left_out_of_the_order_line(brief):
    s = _opened(brief)
    s.hear("Sorry, raita is finished today.")
    assert 'say exactly "I\'d like two chicken biryani for delivery, please."' in s.add_item("chicken biryani", 2).message


@pytest.fixture
def no_model_load(monkeypatch):
    monkeypatch.setattr(WhisperSTTService, "_load", lambda self: None)


def test_the_hint_names_the_brief_items_and_substitutes(brief):
    hint = stt_hint(brief)
    for line in brief.wanted:
        assert line.item in hint and all(sub in hint for sub in line.substitutes)
    assert "Rs" not in hint and "fee" not in hint  # only item names (the Groq hint with fee words was echoed back)


def test_local_whisper_gets_the_hint_as_its_initial_prompt(brief, no_model_load):
    stt = build_stt(Settings(google_api_key="g"), brief)
    assert isinstance(stt, WhisperSTTService) and stt._settings.initial_prompt == stt_hint(brief)


def test_a_line_that_is_only_hint_words_is_an_echo(brief):
    words = stt_hint(brief)
    assert echoes_hint("Restaurant order: chicken biryani, raita, chicken karahi, chicken pulao.", words)
    assert not echoes_hint("Chicken karahi for 1400 and chicken pulao for 400.", words)
    assert not echoes_hint("Chicken biryani.", words)  # short replies are kept


def test_an_echoed_hint_is_dropped_not_heard(brief, no_model_load, monkeypatch):
    stt = build_stt(Settings(google_api_key="g"), brief)

    async def fake(self, audio):
        yield TranscriptionFrame("Restaurant order: chicken biryani, raita, chicken karahi, chicken pulao.", "u", "t")
        yield TranscriptionFrame("No tax.", "u", "t")

    monkeypatch.setattr(WhisperSTTService, "run_stt", fake)

    async def run():
        return [f.text async for f in stt.run_stt(b"\x00\x00" * 1600)]

    assert asyncio.run(run()) == ["No tax."]


def test_the_order_line_is_asked_for_once(brief):
    """Scored run 13 happy_path: with "before anything else" the bot said the order line again a turn later."""
    r = _opened(brief).add_item("chicken biryani", 2)
    assert r.message.endswith(f'say exactly "{ORDER_LINE}", once.') and "before anything else" not in r.message
