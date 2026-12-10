"""A short "Okay." when a turn starts with a tool call (docs/superpowers/specs/2026-12-06-faster-replies-design.md).

Why: in voice-mode call 20261206-001122 every turn that recorded something paid a second Gemini request (0.65-0.8 s)
before the bot said anything. A person says "Okay." while writing a price down; the bot does the same, once per
restaurant turn, and never doubles it ("Okay. Okay, ...").
"""

import asyncio
from datetime import datetime
from types import SimpleNamespace

from pipecat.frames.frames import TTSSpeakFrame

from order_agent.config import Settings, load_settings
from order_agent.jobs.restaurant_order.call import CallController
from order_agent.jobs.restaurant_order.lines import SpokenTextGuard
from order_agent.heads.voice.acknowledge import attach_acknowledgement

NOW = datetime(2026, 11, 23, 19, 30)


def _controller(brief, tmp_path, hooks=None):
    c = CallController(brief, reports_dir=tmp_path, now=NOW, hooks=hooks)
    c.restaurant_spoke("Biryani is 900 each, delivery 150.")
    return c


def test_a_turn_that_starts_with_a_tool_call_is_acknowledged_once(brief, tmp_path):
    c = _controller(brief, tmp_path)
    assert c.acknowledgement(["add_item"]) == "Okay."
    assert c.acknowledgement(["set_fees"]) is None  # the re-run after the tool result: same restaurant turn


def test_no_acknowledgement_once_the_agent_has_said_something_this_turn(brief, tmp_path):
    c = _controller(brief, tmp_path)
    c.agent_spoke("Two chicken biryani, please.")
    assert c.acknowledgement(["add_item"]) is None


def test_each_new_restaurant_turn_can_be_acknowledged_and_the_word_varies(brief, tmp_path):
    c = _controller(brief, tmp_path)
    first = c.acknowledgement(["add_item"])
    c.restaurant_spoke("Raita is 150.")
    second = c.acknowledgement(["add_item"])
    assert {first, second} == {"Okay.", "Alright."}


def test_no_acknowledgement_before_the_restaurant_speaks_on_hang_up_or_after_the_call(brief, tmp_path):
    fresh = CallController(brief, reports_dir=tmp_path, now=NOW)
    assert fresh.acknowledgement(["add_item"]) is None
    c = _controller(brief, tmp_path)
    assert c.acknowledgement(["end_call"]) is None
    asyncio.run(c.drop())
    c.restaurant_spoke("Hello?")
    assert c.acknowledgement(["add_item"]) is None


def test_the_next_sentence_does_not_start_with_a_second_okay(brief, tmp_path):
    c = _controller(brief, tmp_path)
    c.acknowledgement(["add_item"])
    assert c.after_acknowledgement("Okay, and is there a delivery fee?") == "And is there a delivery fee?"
    assert c.after_acknowledgement("Okay, thank you.") == "Okay, thank you."  # only the sentence right after it


def test_without_an_acknowledgement_sentences_are_unchanged(brief, tmp_path):
    c = _controller(brief, tmp_path)
    assert c.after_acknowledgement("Okay, and is there a delivery fee?") == "Okay, and is there a delivery fee?"


def test_the_speech_guard_applies_the_rewrite_before_speaking_and_reporting(brief, tmp_path):
    spoken = []
    guard = SpokenTextGuard(on_spoken=spoken.append, rewrite=lambda t: t.replace("Alright, s", "S"))
    assert asyncio.run(guard("Alright, so two biryani.", "sentence")) == "So two biryani."
    assert spoken == ["So two biryani."]


class _FakeLLM:
    def __init__(self):
        self.handlers = {}

    def add_event_handler(self, name, handler):
        self.handlers.setdefault(name, []).append(handler)


class _FakeTTS:
    def __init__(self):
        self.frames = []

    async def queue_frame(self, frame):
        self.frames.append(frame)


def test_the_voice_head_speaks_the_acknowledgement_through_the_tts(brief, tmp_path):
    llm, tts, c = _FakeLLM(), _FakeTTS(), _controller(brief, tmp_path)
    attach_acknowledgement(llm, tts, c)
    (handler,) = llm.handlers["on_function_calls_started"]
    calls = [SimpleNamespace(function_name="add_item")]
    asyncio.run(handler(llm, calls))
    asyncio.run(handler(llm, calls))
    assert [f.text for f in tts.frames if isinstance(f, TTSSpeakFrame)] == ["Okay."]


def test_the_acknowledgement_setting_is_read_from_the_environment(monkeypatch):
    assert Settings(google_api_key="g").acknowledge == "on"
    monkeypatch.setenv("GOOGLE_API_KEY", "g")
    monkeypatch.setenv("ORDER_AGENT_ACK", "off")
    assert load_settings().acknowledge == "off"


# -- 2026-12-06, Saif's second browser call: "Okay." only where a person would say one ---------------------------

from order_agent.jobs.restaurant_order.acknowledge import worth_acknowledging  # noqa: E402


def test_no_acknowledgement_after_a_plain_question(brief, tmp_path):
    c = CallController(brief, reports_dir=tmp_path, now=NOW)
    c.restaurant_spoke("Hi, what would you like to order?")
    assert c.acknowledgement(["add_item"]) is None


def test_a_turn_in_pieces_is_still_acknowledged(brief, tmp_path):
    c = CallController(brief, reports_dir=tmp_path, now=NOW)
    c.restaurant_spoke("Biryani is 300 and raita 50.")
    c.restaurant_spoke("Would you like to proceed?")
    assert c.acknowledgement(["set_price"]) == "Okay."


def test_a_read_back_with_only_quantities_is_not_acknowledged(brief, tmp_path):
    c = CallController(brief, reports_dir=tmp_path, now=NOW)
    c.restaurant_spoke("Your two chicken biryani is correct.")
    assert c.acknowledgement(["confirm_order"]) is None


def test_what_is_worth_acknowledging():
    assert worth_acknowledging("No tax.") and worth_acknowledging("Biryani is finished today.")
    assert worth_acknowledging("It will take 45 minutes.")
    assert not worth_acknowledging("Would you like to proceed?")


def test_a_filler_only_sentence_after_an_acknowledgement_is_dropped(brief, tmp_path):
    c = _controller(brief, tmp_path)
    c.acknowledgement(["add_item"])
    assert c.after_acknowledgement("Okay.") == ""
    assert c.after_acknowledgement("Okay, and the delivery time?") == "And the delivery time?"


def test_the_acknowledgement_is_not_written_to_the_llm_context(brief, tmp_path):
    """Saif's browser call 2026-12-07 00:22 (bot log browser_call7): after "Okay." the model's own reply ("I'd like two
    chicken biryani and one raita ...") was missing from its context. Offline repro: a TTSSpeakFrame written to the
    context ends with LLMAssistantPushAggregationFrame, which closes the assistant turn the model's reply belongs to, so
    the reply's text is dropped. Kept out of the context, the utterance sends no such frame and the reply is kept."""
    llm, tts, c = _FakeLLM(), _FakeTTS(), _controller(brief, tmp_path)
    attach_acknowledgement(llm, tts, c)
    (handler,) = llm.handlers["on_function_calls_started"]
    asyncio.run(handler(llm, [SimpleNamespace(function_name="add_item")]))
    (frame,) = [f for f in tts.frames if isinstance(f, TTSSpeakFrame)]
    assert frame.append_to_context is False
