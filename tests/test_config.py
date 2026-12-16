from datetime import datetime

from order_agent.config import load_settings, pick_model


def _clean(monkeypatch):
    for name in ("ORDER_AGENT_MODEL", "ORDER_AGENT_FALLBACK_MODEL", "ORDER_REPORTS_DIR",
                 "ORDER_BRIEF", "ORDER_CALL_TIME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")


def test_load_settings_defaults(monkeypatch):
    _clean(monkeypatch)
    s = load_settings()
    assert s.model == "gemini-3.5-flash-lite"
    assert s.fallback_model == "gemini-2.5-flash"


def test_load_settings_call_time(monkeypatch):
    _clean(monkeypatch)
    monkeypatch.setenv("ORDER_CALL_TIME", "2026-11-23T19:30:00")
    assert load_settings().call_time == datetime(2026, 11, 23, 19, 30)


async def test_pick_model_uses_fallback_when_probe_fails(monkeypatch):
    _clean(monkeypatch)

    async def probe(model):
        return False

    assert await pick_model(load_settings(), probe) == "gemini-2.5-flash"


async def test_pick_model_primary_ok(monkeypatch):
    _clean(monkeypatch)

    async def probe(model):
        return True

    assert await pick_model(load_settings(), probe) == "gemini-3.5-flash-lite"


def test_groq_key_optional(monkeypatch):
    import order_agent.config as config

    _clean(monkeypatch)
    monkeypatch.setattr(config, "load_dotenv", lambda *a, **k: None)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    assert load_settings().groq_api_key is None
    monkeypatch.setenv("GROQ_API_KEY", "g")
    assert load_settings().groq_api_key == "g"


_LIVEKIT_VARS = ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET", "ORDER_AGENT_INTERNAL_TOKEN",
                 "ORDER_AGENT_WEB_URL", "ORDER_AGENT_TURN")


def _no_livekit_env(monkeypatch):
    """No .env and none of the LiveKit head's variables: each test sets only what it needs."""
    import order_agent.config as config

    _clean(monkeypatch)
    monkeypatch.setattr(config, "load_dotenv", lambda *a, **k: None)
    for name in _LIVEKIT_VARS:
        monkeypatch.delenv(name, raising=False)


def test_livekit_settings_read_from_env(monkeypatch):
    _no_livekit_env(monkeypatch)
    monkeypatch.setenv("LIVEKIT_URL", "ws://127.0.0.1:7880")
    monkeypatch.setenv("LIVEKIT_API_KEY", "devkey")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "test-secret")
    s = load_settings()
    assert (s.livekit_url, s.livekit_api_key, s.livekit_api_secret) == ("ws://127.0.0.1:7880", "devkey", "test-secret")
    assert s.livekit_configured is True


def test_livekit_unconfigured_when_vars_missing(monkeypatch):
    _no_livekit_env(monkeypatch)
    s = load_settings()
    assert (s.livekit_url, s.livekit_api_key, s.livekit_api_secret) == (None, None, None)
    assert s.livekit_configured is False
    monkeypatch.setenv("LIVEKIT_URL", "wss://example.livekit.cloud")
    monkeypatch.setenv("LIVEKIT_API_KEY", "key")
    assert load_settings().livekit_configured is False  # the secret is missing


def test_internal_token_and_web_url_defaults(monkeypatch):
    _no_livekit_env(monkeypatch)
    s = load_settings()
    assert s.internal_token is None
    assert s.web_url == "http://127.0.0.1:7860"
    monkeypatch.setenv("ORDER_AGENT_INTERNAL_TOKEN", "test-token")
    monkeypatch.setenv("ORDER_AGENT_WEB_URL", "http://127.0.0.1:9000")
    s = load_settings()
    assert (s.internal_token, s.web_url) == ("test-token", "http://127.0.0.1:9000")


def test_turn_setting_defaults_to_v1_mini_and_accepts_vad(monkeypatch):
    import pytest
    from pydantic import ValidationError

    _no_livekit_env(monkeypatch)
    assert load_settings().turn == "v1-mini"
    monkeypatch.setenv("ORDER_AGENT_TURN", "vad")
    assert load_settings().turn == "vad"
    monkeypatch.setenv("ORDER_AGENT_TURN", "v1")  # the metered cloud model is not an option (research R6)
    with pytest.raises(ValidationError):
        load_settings()


def test_settings_repr_hides_livekit_secret_and_token(monkeypatch):
    _no_livekit_env(monkeypatch)
    monkeypatch.setenv("LIVEKIT_API_SECRET", "very-secret-value")
    monkeypatch.setenv("ORDER_AGENT_INTERNAL_TOKEN", "very-secret-token")
    s = load_settings()
    for text in (repr(s), str(s)):
        assert "very-secret-value" not in text
        assert "very-secret-token" not in text
