"""Speech to text: Groq first, local Whisper as a hedge (docs/superpowers/specs/2026-12-06-faster-replies-design.md).

Groq's hosted Whisper answered in 0.19 s against 0.58 s locally, with every amount right. Local Whisper starts only
when Groq is slow or fails, so a Groq problem costs at most the hedge delay, never the turn.
"""

import asyncio
from types import SimpleNamespace

import pytest
from pipecat.frames.frames import TranscriptionFrame
from pipecat.services.whisper.stt import WhisperSTTService

from order_agent.config import Settings, load_settings
from order_agent.heads.voice.fast_stt import (
    HedgedWhisperSTTService,
    LocalWhisperSTTService,
    build_stt,
    echoes_hint,
    first_transcript,
    is_whisper_phantom,
    speech_text,
    stt_hint,
)

HEDGE = 0.05


def _after(secs: float, text: str | None = None, error: Exception | None = None, log: list | None = None, name: str = ""):
    async def run():
        if log is not None:
            log.append(name)
        await asyncio.sleep(secs)
        if error is not None:
            raise error
        return text

    return run


def _run(remote, local):
    return asyncio.run(first_transcript(remote, local, hedge_after=HEDGE))


def test_a_fast_remote_answer_is_used_and_local_never_starts():
    started = []
    text, source = _run(_after(0.01, "Biryani is 900.", log=started, name="remote"), _after(0.01, "local", log=started, name="local"))
    assert (text, source) == ("Biryani is 900.", "groq")
    assert started == ["remote"]


def test_a_failed_remote_falls_back_to_local_at_once():
    text, source = _run(_after(0.0, error=RuntimeError("503")), _after(0.01, "Biryani is 900."))
    assert (text, source) == ("Biryani is 900.", "local")


def test_a_slow_remote_is_hedged_and_the_quicker_local_answer_wins():
    text, source = _run(_after(1.0, "remote"), _after(0.01, "Biryani is 900."))
    assert (text, source) == ("Biryani is 900.", "local")


def test_a_slow_remote_still_wins_if_it_answers_before_local():
    text, source = _run(_after(HEDGE + 0.02, "Biryani is 900."), _after(1.0, "local"))
    assert (text, source) == ("Biryani is 900.", "groq")


def test_a_remote_failing_after_the_hedge_leaves_the_local_answer():
    text, source = _run(_after(HEDGE + 0.01, error=RuntimeError("timeout")), _after(0.1, "Biryani is 900."))
    assert (text, source) == ("Biryani is 900.", "local")


def test_silence_from_the_remote_is_an_answer_not_a_failure():
    started = []
    assert _run(_after(0.01, "", log=started, name="remote"), _after(0.01, "local", log=started, name="local")) == ("", "groq")
    assert started == ["remote"]


def test_both_failing_gives_no_text():
    assert _run(_after(0.0, error=RuntimeError("503")), _after(0.0, error=RuntimeError("no model"))) == ("", "none")


def test_segments_that_are_probably_not_speech_are_dropped_like_local_whisper():
    segments = [SimpleNamespace(text=" Biryani is 900.", no_speech_prob=0.01), {"text": " Thank you.", "no_speech_prob": 0.9}]
    assert speech_text(segments, 0.4) == "Biryani is 900."


@pytest.fixture
def no_model_load(monkeypatch):
    monkeypatch.setattr(WhisperSTTService, "_load", lambda self: None)


def test_with_a_groq_key_speech_goes_to_groq_first(brief, no_model_load):
    assert isinstance(build_stt(Settings(google_api_key="g", groq_api_key="k", stt="groq"), brief), HedgedWhisperSTTService)


def test_groq_is_sent_no_hint_prompt(brief, no_model_load):
    """Saif's browser call (2026-12-06): with a hint prompt, Whisper returned the hint itself ("Prices in Rs, delivery
    fee, tax, minimum order.") for lines starting "There's ...", so the bot never heard the answer and asked again."""
    stt = build_stt(Settings(google_api_key="g", groq_api_key="k", stt="groq"), brief)
    sent = {}

    async def create(**kwargs):
        sent.update(kwargs)
        return SimpleNamespace(segments=[SimpleNamespace(text="There's no tax.", no_speech_prob=0.01)])

    stt._groq = SimpleNamespace(audio=SimpleNamespace(transcriptions=SimpleNamespace(create=create)))
    assert asyncio.run(stt._groq_text(b"\x00\x00" * 1600)) == "There's no tax."
    assert "prompt" not in sent


def test_without_a_groq_key_or_with_local_chosen_only_local_whisper_runs(brief, no_model_load):
    assert type(build_stt(Settings(google_api_key="g"), brief)) is LocalWhisperSTTService
    assert type(build_stt(Settings(google_api_key="g", groq_api_key="k", stt="local"), brief)) is LocalWhisperSTTService


def test_the_stt_setting_is_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "g")
    monkeypatch.setenv("ORDER_AGENT_STT", "local")
    assert load_settings().stt == "local"


def test_hint_unchanged_without_menu(brief):
    assert stt_hint(brief) == "Restaurant order: chicken biryani, chicken karahi, chicken pulao, raita."
    assert stt_hint(brief, None) == stt_hint(brief)


def test_hint_uses_menu_names(brief):
    hint = stt_hint(brief, ["chicken karahi", "seekh kebab", "chicken karahi", "naan"])
    assert hint == "Restaurant order: chicken karahi, seekh kebab, naan."


def test_hint_menu_names_drop_parenthesised_sizes(brief):
    hint = stt_hint(brief, ["chicken karahi (half)", "chicken karahi (full)", "daal (spicy) mash"])
    assert hint == "Restaurant order: chicken karahi, daal mash."


def test_menu_brief_without_names_gives_empty_safe_hint(make_brief):
    menu_brief = make_brief(wanted=[], goal="dinner for two", restaurant="Bundu Khan")
    assert stt_hint(menu_brief) == "Restaurant order."
    assert stt_hint(menu_brief, []) == "Restaurant order."


def test_echo_guard_works_with_menu_hint(brief):
    hint = stt_hint(brief, ["chicken karahi (half)", "seekh kebab", "naan"])
    assert echoes_hint("chicken karahi seekh kebab naan", hint)
    assert not echoes_hint("the karahi is nine hundred rupees today", hint)


def test_build_stt_prompts_local_whisper_with_menu_names(brief, no_model_load):
    stt = build_stt(Settings(google_api_key="g"), brief, ["seekh kebab", "naan"])
    assert stt._settings.initial_prompt == "Restaurant order: seekh kebab, naan."


def _menu_hint(brief, restaurant_id: str) -> str:
    from pathlib import Path

    from order_agent.model.restaurant import load_restaurant

    path = Path(__file__).resolve().parents[1] / "restaurants" / f"{restaurant_id}.yaml"
    return stt_hint(brief, load_restaurant(path).item_names())


def test_menu_hint_keeps_replies_that_only_name_dishes(brief):
    """Final review #2: a restaurant listing a few dishes is not the menu hint coming back."""
    bundu, crumble = _menu_hint(brief, "bundu_khan"), _menu_hint(brief, "crumble")
    assert not echoes_hint("Chicken tikka, malai boti, mutton seekh kabab.", bundu, menu=True)
    assert not echoes_hint("Chocolate chip cookie, double chocolate cookie and peanut butter cookie.", crumble, menu=True)


def test_menu_hint_still_drops_a_near_verbatim_echo(brief):
    bundu, crumble = _menu_hint(brief, "bundu_khan"), _menu_hint(brief, "crumble")
    assert echoes_hint(bundu, bundu, menu=True)
    assert echoes_hint("Restaurant order: chicken tikka, malai boti, naan.", bundu, menu=True)  # the prefix words
    assert echoes_hint(  # no prefix, but nearly every hint word
        "chocolate chip cookie, double chocolate cookie, oatmeal raisin cookie, peanut butter cookie, fudge brownie, "
        "walnut brownie, oreo shake, mango shake", crumble, menu=True)


def test_fixed_hint_echo_rule_unchanged(brief):
    hint = stt_hint(brief)
    assert echoes_hint("chicken biryani chicken karahi", hint)
    assert echoes_hint("chicken biryani chicken karahi", hint, menu=False)


def test_menu_stt_keeps_names_only_reply(brief, no_model_load, monkeypatch):
    stt = build_stt(Settings(google_api_key="g"), brief, ["chicken tikka", "malai boti", "mutton seekh kabab", "beef seekh kabab",
                                                          "naan", "roghni naan", "dal makhani", "sweet lassi"])

    async def fake(self, audio):
        yield TranscriptionFrame("Chicken tikka, malai boti, mutton seekh kabab.", "u", "t")
        yield TranscriptionFrame("Restaurant order: chicken tikka, malai boti, naan.", "u", "t")

    monkeypatch.setattr(WhisperSTTService, "run_stt", fake)

    async def run():
        return [f.text async for f in stt.run_stt(b"\x00\x00" * 1600)]

    assert asyncio.run(run()) == ["Chicken tikka, malai boti, mutton seekh kabab."]


# Saif's live call 20261210-141442: after the last restaurant line, local Whisper heard silence as a YouTube outro.
PHANTOM = ("Thank you for watching, please subscribe to my channel if you like this video, and don't forget to press "
           "the bell icon to get notifications of all my latest updates.")


def test_whisper_phantom_phrases_are_recognised():
    assert is_whisper_phantom(PHANTOM)
    for text in ("Thank you for watching!", "Thanks for watching.", "Please subscribe.", "Like this video.",
                 "See you in the next video.", "Press the bell icon.", "THANK YOU FOR WATCHING",
                 "Don't forget to subscribe.", "Thanks for watching, bye!"):
        assert is_whisper_phantom(text), text


def test_real_restaurant_lines_with_thank_you_are_kept():
    for text in ("Thank you, your order is confirmed.", "Thank you.", "Thanks.", "",
                 "Thank you for your order, it will be 2,490 rupees.", "The delivery time will be 45 minutes."):
        assert not is_whisper_phantom(text), text


@pytest.mark.parametrize("menu_names", [None, ["chicken tikka", "malai boti", "chicken karahi"]])
def test_local_stt_drops_a_phantom_transcript_in_both_modes(brief, no_model_load, monkeypatch, menu_names):
    stt = build_stt(Settings(google_api_key="g"), brief, menu_names)

    async def fake(self, audio):
        yield TranscriptionFrame(PHANTOM, "u", "t")
        yield TranscriptionFrame("Thank you, your order is confirmed.", "u", "t")
        yield TranscriptionFrame("Thank you.", "u", "t")

    monkeypatch.setattr(WhisperSTTService, "run_stt", fake)

    async def run():
        return [f.text async for f in stt.run_stt(b"\x00\x00" * 1600)]

    assert asyncio.run(run()) == ["Thank you, your order is confirmed.", "Thank you."]
