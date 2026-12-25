"""heads/voice/replay_target: the restaurant agent on the Pipecat head, as voiceregress replays it."""

from datetime import datetime, timezone

import pytest
from pipecat.services.google.llm import GoogleLLMService

from order_agent.config import Settings
from order_agent.heads.voice import replay_target

INPUTS = {"job_id": "restaurant_order", "choice_id": "bundu_khan",
          "fields": {"what": "Dinner for 2", "budget_pkr": "3000", "avoid": ["beef"], "deliver_by": "22:00"}}
AT = datetime(2026, 12, 18, 10, 44, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.setattr(replay_target, "load_settings", lambda: Settings(google_api_key="k", model="m-1"))
    # voiceregress is not a dependency: its ReplayAgent is loaded only when a replay builds the agent
    monkeypatch.setattr(replay_target, "_replay_agent", lambda llm, context: (llm, context))


def test_the_agent_has_the_jobs_prompt_tools_and_model(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # it runs from any folder
    llm, context = replay_target.build(INPUTS, AT)
    assert isinstance(llm, GoogleLLMService)
    assert llm._settings.model == "m-1"
    assert "Dinner for 2" in llm._settings.system_instruction and "3000" in llm._settings.system_instruction
    assert {"confirm_order", "plan_order"} <= {t.name for t in context.tools.standard_tools}


def test_its_tools_have_no_handler():
    """A replay never runs a tool: nothing is registered that could place an order."""
    _, context = replay_target.build(INPUTS, AT)
    assert all(t.handler is None for t in context.tools.standard_tools)


def test_bad_inputs_are_explained():
    with pytest.raises(ValueError, match="nope"):
        replay_target.build({**INPUTS, "choice_id": "nope"}, AT)


def test_the_recogniser_is_the_heads_own_whisper_with_the_menu_as_hints(monkeypatch):
    """voiceregress audio tests on Pipecat: the clip goes into the recogniser a call on this head would use."""
    from pipecat.services.whisper.stt import WhisperSTTService

    monkeypatch.setattr(WhisperSTTService, "_load", lambda self: None)  # no model is loaded in a unit test
    monkeypatch.setattr(replay_target, "load_settings", lambda: Settings(whisper_model="base"))
    recogniser = replay_target.build_stt(INPUTS, AT)
    assert isinstance(recogniser, WhisperSTTService)
    assert recogniser._settings.model == "base"
    assert "chicken karahi" in recogniser._settings.initial_prompt.lower()


def test_the_recogniser_never_sends_a_clip_to_groq_nor_saves_it(monkeypatch, tmp_path):
    """With ORDER_AGENT_STT=groq the head sends audio to Groq first: a replay says so instead of doing it quietly.
    ORDER_AGENT_SAVE_AUDIO would write each replayed segment beside the real calls' audio."""
    from pipecat.services.whisper.stt import WhisperSTTService

    monkeypatch.setattr(WhisperSTTService, "_load", lambda self: None)
    monkeypatch.setattr(replay_target, "load_settings", lambda: Settings(stt="groq", groq_api_key="k"))
    with pytest.raises(ValueError, match="ORDER_AGENT_STT=local"):
        replay_target.build_stt(INPUTS, AT)
    monkeypatch.setattr(replay_target, "load_settings", lambda: Settings(save_audio=tmp_path))
    replay_target.build_stt(INPUTS, AT)
    assert list(tmp_path.iterdir()) == []
    assert type(replay_target.build_stt(INPUTS, AT)).__name__ == "LocalWhisperSTTService"  # not the recording one
