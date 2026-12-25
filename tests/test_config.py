from datetime import datetime

from order_agent.config import Settings, load_settings, pick_model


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


# --- phone calls (spec 012)

_PHONE_VARS = ("ORDER_AGENT_LIVEKIT_NAME", "ORDER_AGENT_PHONES", "ORDER_AGENT_SIP_HOST", "ORDER_AGENT_SIP_USER",
               "ORDER_AGENT_SIP_PASSWORD", "ORDER_AGENT_SIP_FROM", "ORDER_AGENT_PHONE_ATTEMPTS",
               "ORDER_AGENT_PHONE_RETRY_SECS", "ORDER_AGENT_PHONE_RING_SECS")
_LINE_VARS = ("ORDER_AGENT_LINE_NAME", "ORDER_AGENT_LINE_USER", "ORDER_AGENT_LINE_PASSWORD")


def _no_phone_env(monkeypatch):
    _no_livekit_env(monkeypatch)
    for name in (*_PHONE_VARS, *_LINE_VARS):
        monkeypatch.delenv(name, raising=False)


def test_phone_settings_defaults(monkeypatch):
    _no_phone_env(monkeypatch)
    s = load_settings()
    assert s.livekit_name == "order-agent"
    assert str(s.phones_path) == "phones.yaml"
    assert (s.sip_host, s.sip_user, s.sip_password, s.sip_from) == (None, None, None, None)
    assert (s.phone_attempts, s.phone_retry_secs, s.phone_ring_secs) == (3, 30, 30)


def test_phone_settings_read_from_env_and_the_password_is_hidden(monkeypatch):
    _no_phone_env(monkeypatch)
    for name, value in zip(_PHONE_VARS, ("order-agent-test", "other.yaml", "sip.example.com", "agent",
                                         "very-secret-phone", "+15550100", "2", "5", "12")):
        monkeypatch.setenv(name, value)
    s = load_settings()
    assert (s.livekit_name, str(s.phones_path), s.sip_host, s.sip_user, s.sip_from) == (
        "order-agent-test", "other.yaml", "sip.example.com", "agent", "+15550100")
    assert s.sip_password == "very-secret-phone" and "very-secret-phone" not in repr(s)
    assert (s.phone_attempts, s.phone_retry_secs, s.phone_ring_secs) == (2, 5, 12)


def test_help_line_settings_and_its_hidden_password(monkeypatch):
    _no_phone_env(monkeypatch)
    s = load_settings()
    assert (s.line_name, s.line_user, s.line_password) == (None, None, None)
    for name, value in zip(_LINE_VARS, ("helpline", "caller", "very-secret-line")):
        monkeypatch.setenv(name, value)
    s = load_settings()
    assert (s.line_name, s.line_user, s.line_password) == ("helpline", "caller", "very-secret-line")
    assert "very-secret-line" not in repr(s)


def test_phone_attempts_are_never_more_than_three():
    """FR-005: at most 3 attempts in total, whatever the settings say."""
    import pytest
    from pydantic import ValidationError

    for wrong in ({"phone_attempts": 4}, {"phone_attempts": 0}, {"phone_ring_secs": 0}, {"phone_retry_secs": -1}):
        with pytest.raises(ValidationError):
            Settings(**wrong)


def test_sip_encryption_defaults_to_allow_and_is_read_from_env(monkeypatch):
    import pytest
    from pydantic import ValidationError

    monkeypatch.delenv("ORDER_AGENT_SIP_ENCRYPTION", raising=False)
    assert load_settings().sip_encryption == "allow"
    monkeypatch.setenv("ORDER_AGENT_SIP_ENCRYPTION", "require")
    assert load_settings().sip_encryption == "require"
    with pytest.raises(ValidationError):
        Settings(sip_encryption="maybe")


def test_stt_setting_takes_local_deepgram_and_groq(monkeypatch):
    _clean(monkeypatch)
    monkeypatch.delenv("ORDER_AGENT_STT", raising=False)
    monkeypatch.delenv("ORDER_AGENT_DEEPGRAM_MODEL", raising=False)
    s = load_settings()
    assert s.stt == "deepgram" and s.deepgram_model == "deepgram/nova-3"  # spec 013 T014: Deepgram is the default
    monkeypatch.setenv("ORDER_AGENT_STT", "deepgram")
    monkeypatch.setenv("ORDER_AGENT_DEEPGRAM_MODEL", "deepgram/nova-2")
    s = load_settings()
    assert s.stt == "deepgram" and s.deepgram_model == "deepgram/nova-2"
    assert Settings(stt="groq").stt == "groq"  # still valid for the Pipecat head


def test_stt_setting_refuses_other_values():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Settings(stt="whisperx")


def test_more_models_by_default_a_list_and_none_turns_them_off(monkeypatch):
    """Both models ran out of their free daily quota on 2026-12-26; the quota is counted per model. (Changed the
    same day, reason: the third model became a list, so tests and busy days can't use up the demo's quota.)"""
    _clean(monkeypatch)
    monkeypatch.delenv("ORDER_AGENT_MORE_MODELS", raising=False)
    assert load_settings().more_models == ("gemini-3.1-flash-lite",)
    monkeypatch.setenv("ORDER_AGENT_MORE_MODELS", "gemini-a, gemini-b")
    assert load_settings().more_models == ("gemini-a", "gemini-b")
    monkeypatch.setenv("ORDER_AGENT_MORE_MODELS", "none")
    assert load_settings().more_models == ()
