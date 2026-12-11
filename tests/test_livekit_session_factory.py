"""The AgentSession built from Settings (spec 011 T043, research R2, R6, R12; FR-006). Fake speech models, no
network: the Gemini plugin is only constructed."""

from livekit.agents import AgentSession, inference, tts, vad
from livekit.plugins import google

from livekit_fakes import FakeJob
from order_agent.config import Settings
from order_agent.heads.livekit import session_factory
from order_agent.heads.livekit.local_stt import WhisperSTT
from order_agent.heads.livekit.local_tts import ClauseTokenizer, KokoroTTS
from order_agent.heads.livekit.session_factory import (
    GENAI_ATTEMPTS,
    LLM_TIMEOUT_SECS,
    MAX_TOOL_STEPS,
    SpeechModels,
    build_llm,
    build_session,
    choose_model,
    room_options,
)
from order_agent.heads.shared.gemini_probe import llm_http_options


class FakeVAD(vad.VAD):
    def __init__(self):
        super().__init__(capabilities=vad.VADCapabilities(update_interval=0.032))

    def stream(self):  # pragma: no cover - never started in these tests
        raise NotImplementedError


class FakeWhisper:
    def transcribe(self, samples, **kwargs):  # pragma: no cover - never called here
        return iter([]), None


class FakeKokoro:
    def create_stream(self, text, **kwargs):  # pragma: no cover - never called here
        raise NotImplementedError


def _session(settings: Settings) -> AgentSession:
    models = SpeechModels(whisper=FakeWhisper(), kokoro=FakeKokoro(), vad=FakeVAD())
    return build_session(settings, FakeJob(), models=models, llm=google.LLM(model="gemini-2.5-flash", api_key="test"))


async def test_default_session_options():
    s = _session(Settings())
    opts = s.options
    detector = opts.turn_handling["turn_detection"]
    assert isinstance(detector, inference.TurnDetector) and detector.model == "turn-detector-v1-mini"
    assert opts.interruption["mode"] == "vad" and opts.interruption["resume_false_interruption"] is True
    assert opts.preemptive_generation["enabled"] is True and opts.preemptive_generation["preemptive_tts"] is False
    # LiveKit's own endpointing defaults for its streaming (audio) turn detector, not overridden
    assert opts.endpointing["min_delay"] == 0.3 and opts.endpointing["max_delay"] == 2.5
    assert opts.max_tool_steps == MAX_TOOL_STEPS == 10
    assert opts.user_away_timeout is None  # our own opening timer and nudges drive silence
    assert room_options().close_on_disconnect is True


async def test_turn_setting_vad_uses_vad_endpointing():
    s = _session(Settings(turn="vad"))
    assert s.options.turn_handling["turn_detection"] == "vad"
    assert s.options.endpointing["min_delay"] == 0.5 and s.options.endpointing["max_delay"] == 3.0  # VAD defaults


async def test_gemini_llm_uses_pick_model_and_retry_options():
    asked = []

    async def probe(model: str) -> bool:
        asked.append(model)
        return False  # the primary model is not usable today

    settings = Settings(google_api_key="test-key")
    model = await choose_model(settings, probe)
    assert asked == ["gemini-3.5-flash-lite"] and model == "gemini-2.5-flash"
    gemini = build_llm(settings, model)
    assert isinstance(gemini, google.LLM) and gemini.model == "gemini-2.5-flash"
    retry = gemini._opts.http_options.retry_options
    expected = llm_http_options()["retry_options"]
    # Batch 5 review: on LiveKit google-genai tries twice (not 3 times) and LiveKit itself does not retry, so a
    # failing request costs at most about 14 s of silence; the backoff and the retried statuses are the same.
    assert (retry.attempts, retry.initial_delay, retry.exp_base, retry.http_status_codes) == (
        GENAI_ATTEMPTS, expected["initial_delay"], expected["exp_base"], expected["http_status_codes"])
    assert GENAI_ATTEMPTS == 2


async def test_livekit_does_not_retry_the_llm_on_top_of_google_genai():
    opts = _session(Settings()).conn_options.llm_conn_options
    assert opts.max_retry == 0  # google-genai's own retries are the only ones
    assert opts.timeout == LLM_TIMEOUT_SECS == 6.0  # what each request is sent with: the test below
    # A failing LLM costs at most about 14 s of silence before the unavailable line: two 6 s tries and the backoff.
    worst = GENAI_ATTEMPTS * LLM_TIMEOUT_SECS + llm_http_options()["retry_options"]["initial_delay"]
    assert worst <= 14.0


async def test_each_gemini_request_is_sent_with_a_6000_ms_timeout():
    """Review M5: the timeout google-genai actually gets on a request (the plugin turns conn_options into it)."""
    from types import SimpleNamespace

    from livekit.agents import llm as lk_llm

    sent = []

    async def generate_content_stream(*, model, contents, config):
        sent.append(config)
        raise RuntimeError("stop after the request is built")

    gemini = build_llm(Settings(google_api_key="test-key"), "gemini-3.5-flash-lite")
    gemini._client = SimpleNamespace(vertexai=False, aio=SimpleNamespace(models=SimpleNamespace(
        generate_content_stream=generate_content_stream)))
    ctx = lk_llm.ChatContext()
    ctx.add_message(role="user", content="Hello")
    stream = gemini.chat(chat_ctx=ctx, conn_options=_session(Settings()).conn_options.llm_conn_options)
    try:
        async for _chunk in stream:
            pass
    except Exception:
        pass
    finally:
        await stream.aclose()
    assert len(sent) == 1  # no LiveKit retry
    assert sent[0].http_options.timeout == 6000
    assert sent[0].http_options.retry_options.attempts == GENAI_ATTEMPTS


async def test_whisper_and_kokoro_by_default(monkeypatch):
    loaded = []
    monkeypatch.setattr(session_factory, "load_whisper_model", lambda name: loaded.append(("whisper", name)) or FakeWhisper())
    monkeypatch.setattr(session_factory, "load_kokoro", lambda: loaded.append(("kokoro",)) or FakeKokoro())
    monkeypatch.setattr(session_factory.silero.VAD, "load", classmethod(lambda cls: loaded.append(("vad",)) or FakeVAD()))
    models = session_factory.load_speech_models(Settings(whisper_model="small"))
    assert loaded == [("whisper", "small"), ("kokoro",), ("vad",)]  # the server preloads these once per process
    s = build_session(Settings(), FakeJob(), models=models, llm=google.LLM(model="gemini-2.5-flash", api_key="test"))
    assert isinstance(s.stt, WhisperSTT)
    assert s.stt._hint == FakeJob().stt_hint()  # the job's hint (None for this job)
    assert isinstance(s.tts, tts.StreamAdapter) and isinstance(s.tts._wrapped_tts, KokoroTTS)
    assert isinstance(s.tts._sentence_tokenizer, ClauseTokenizer)
    assert isinstance(s.vad, FakeVAD)
