"""replay_target: the restaurant agent as voiceregress replays it (prompt, tools and model, no rules engine behind it)."""

from datetime import datetime, timezone

import pytest
from livekit.agents import llm

from order_agent.heads.livekit import replay_target
from order_agent.config import Settings

INPUTS = {"job_id": "restaurant_order", "choice_id": "bundu_khan",
          "fields": {"what": "Dinner for 2", "budget_pkr": "3000", "avoid": ["beef"], "deliver_by": "22:00"}}


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.setattr(replay_target, "load_settings", lambda: Settings(google_api_key="k", model="m-1"))


def test_the_agent_has_the_jobs_prompt_tools_and_model(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # it runs from any folder
    agent = replay_target.build(INPUTS, datetime(2026, 12, 18, 10, 44, tzinfo=timezone.utc))
    assert "Dinner for 2" in agent.instructions and "3000" in agent.instructions
    assert {"confirm_order", "plan_order"} <= set(llm.ToolContext(agent.tools).function_tools)
    assert agent.llm.model == "m-1"


async def test_its_tools_do_nothing():
    agent = replay_target.build(INPUTS, datetime(2026, 12, 18, 10, 44, tzinfo=timezone.utc))
    with pytest.raises(RuntimeError):
        await llm.ToolContext(agent.tools).function_tools["confirm_order"](raw_arguments={})


def test_bad_inputs_are_explained():
    with pytest.raises(ValueError, match="nope"):
        replay_target.build({**INPUTS, "choice_id": "nope"}, datetime(2026, 12, 18, tzinfo=timezone.utc))


def test_the_recogniser_is_the_calls_own_without_the_whisper_fallback(monkeypatch):
    """voiceregress audio tests: a gateway failure must show as an error, not as Whisper's words."""
    from livekit.agents import inference

    monkeypatch.setattr(replay_target, "load_settings",
                        lambda: Settings(stt="deepgram", livekit_api_key="k", livekit_api_secret="s"))
    recogniser = replay_target.build_stt(INPUTS, datetime(2026, 12, 18, 10, 44, tzinfo=timezone.utc))
    assert isinstance(recogniser, inference.STT)
    assert recogniser.model == "deepgram/nova-3"
    options = recogniser._opts.extra_kwargs
    assert options["smart_format"] and options["numerals"] and "chicken karahi" in options["keyterm"]


def test_with_local_speech_the_recogniser_is_whisper(monkeypatch):
    from order_agent.heads.livekit.local_stt import WhisperSTT

    monkeypatch.setattr(replay_target, "load_settings", lambda: Settings(stt="local", whisper_model="tiny"))
    monkeypatch.setattr(replay_target, "load_whisper_model", lambda name: f"model {name}")
    recogniser = replay_target.build_stt(INPUTS, datetime(2026, 12, 18, 10, 44, tzinfo=timezone.utc))
    assert isinstance(recogniser, WhisperSTT)


def test_the_replays_recogniser_is_built_by_the_same_code_as_the_calls(monkeypatch):
    from order_agent.heads.livekit import session_factory

    settings = Settings(stt="deepgram", livekit_api_key="k", livekit_api_secret="s")
    monkeypatch.setattr(replay_target, "load_settings", lambda: settings)
    started = datetime(2026, 12, 18, 10, 44, tzinfo=timezone.utc)
    replayed = replay_target.build_stt(INPUTS, started)
    called = session_factory.call_gateway(settings, replay_target._job(INPUTS, started))
    assert replayed._opts.extra_kwargs == called._opts.extra_kwargs and replayed.model == called.model
