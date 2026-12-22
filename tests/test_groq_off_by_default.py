"""Groq is for testing (the judge), not part of the agent (Saif, 2026-12-06).

With a Groq key in .env (the judge needs it), the bot still hears with local Whisper and thinks with Gemini alone.
The Groq speech to text and the Groq backup brain stay available behind ORDER_AGENT_STT=groq and
ORDER_AGENT_BACKUP_LLM=groq.
"""

from pipecat.services.google.llm import GoogleLLMService
from pipecat.services.whisper.stt import WhisperSTTService

from order_agent.config import Settings, load_settings
from order_agent.heads.voice.fast_stt import LocalWhisperSTTService, build_stt
from order_agent.heads.voice.llm_factory import build_bot_llm


def test_with_a_groq_key_the_bot_uses_no_groq_by_default(brief, monkeypatch):
    monkeypatch.setattr(WhisperSTTService, "_load", lambda self: None)
    settings = Settings(google_api_key="g", groq_api_key="k")
    assert settings.stt != "groq" and settings.backup_llm == "none"  # the default (deepgram) is local Whisper on Pipecat
    assert type(build_stt(settings, brief)) is LocalWhisperSTTService
    assert isinstance(build_bot_llm(settings, "x"), GoogleLLMService)


def test_groq_can_still_be_switched_on_from_the_environment(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "g")
    monkeypatch.setenv("ORDER_AGENT_STT", "groq")
    monkeypatch.setenv("ORDER_AGENT_BACKUP_LLM", "groq")
    settings = load_settings()
    assert (settings.stt, settings.backup_llm) == ("groq", "groq")
