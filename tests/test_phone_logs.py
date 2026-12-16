"""LiveKit's own log lines never say who called (spec 012 review M6): not the number, its last digits or its hash."""

import logging

import pytest

from order_agent.heads.livekit.phone.logs import hide_callers


@pytest.fixture
def lines():
    seen = []

    class Keep(logging.Handler):
        def emit(self, record):
            seen.append(self.format(record) + repr({k: v for k, v in record.__dict__.items() if k != "msg"}))

    handler = Keep()
    loggers = [logging.getLogger(name) for name in ("livekit.agents", "livekit", "livekit.plugins.google")]
    for logger in loggers:
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
    yield seen
    for logger in loggers:
        logger.removeHandler(handler)


@pytest.mark.parametrize("name", ["livekit.agents", "livekit", "livekit.plugins.google"])
def test_callers_are_taken_out_of_the_text_and_the_fields(lines, name):
    hide_callers()
    hide_callers()  # each process may ask more than once
    logger = logging.getLogger(name)
    logger.info("closing: %s left", "sip_0a1b2c3d4e5f6071", extra={
        "participant": "sip_+15550100123", "room": "order-agent-phone-in_helpline_x", "name_shown": "Phone 0123",
        "nested": {"identity": "sip_0a1b2c3d4e5f6071", "list": ["sip:+15550100123@203.0.113.9"]}})
    logger.warning("participant sip_0a1b2c3d4e5f6071 and +15550100123")
    text = "".join(lines)
    for secret in ("0a1b2c3d", "5550100123", "0123"):
        assert secret not in text
    assert "left" in text and "order-agent-phone-in_helpline_x" in text and "the caller" in text


def test_other_lines_stay_as_they_are(lines):
    hide_callers()
    logging.getLogger("livekit.agents").info("received job request %d", 5, extra={"job_id": "AJ_sip", "room": "call-1234"})
    assert "received job request 5" in lines[0] and "AJ_sip" in lines[0] and "call-1234" in lines[0]


def test_both_kinds_of_agent_process_ask_for_it(monkeypatch):
    from types import SimpleNamespace

    from order_agent.config import Settings
    from order_agent.heads.livekit import server

    asked = []
    monkeypatch.setattr(server, "hide_callers", lambda: asked.append(True))
    monkeypatch.setattr(server, "load_settings", lambda: Settings(turn="vad"))
    monkeypatch.setattr(server, "load_speech_models", lambda _settings: None)
    server.build_server(Settings(livekit_url="ws://x", livekit_api_key="k", livekit_api_secret="s" * 32))
    server.prewarm(SimpleNamespace(userdata={}))
    assert asked == [True, True]
