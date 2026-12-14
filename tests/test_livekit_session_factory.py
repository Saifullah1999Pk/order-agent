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


def _models(gemini) -> list[str]:
    return [one.model for one in gemini._llm_instances]


async def test_gemini_llm_uses_pick_model_then_the_other_model():
    asked = []

    async def probe(model: str) -> bool:
        asked.append(model)
        return False  # the primary model is not usable today

    settings = Settings(google_api_key="test-key")
    model = await choose_model(settings, probe)
    assert asked == ["gemini-3.5-flash-lite"] and model == "gemini-2.5-flash"
    assert _models(build_llm(settings, model)) == ["gemini-2.5-flash", "gemini-3.5-flash-lite"]
    assert _models(build_llm(settings, "gemini-3.5-flash-lite")) == ["gemini-3.5-flash-lite", "gemini-2.5-flash"]
    same = Settings(google_api_key="test-key", fallback_model="gemini-3.5-flash-lite")
    assert _models(build_llm(same, "gemini-3.5-flash-lite")) == ["gemini-3.5-flash-lite"]


async def test_the_llm_gives_up_within_about_8_seconds():
    """Live call 20261214-162227: two slow replies in a row from one model were 15 s of silence, then a hang-up."""
    opts = _session(Settings()).conn_options.llm_conn_options
    assert opts.max_retry == 0  # the other model is the retry
    assert opts.timeout == LLM_TIMEOUT_SECS == 4.0
    gemini = build_llm(Settings(google_api_key="test-key"), "gemini-3.5-flash-lite")
    assert gemini._attempt_timeout == gemini._first_token_timeout == LLM_TIMEOUT_SECS
    assert gemini._max_retry_per_llm == 0
    for one in gemini._llm_instances:
        assert isinstance(one, google.LLM)
        assert one._opts.http_options.retry_options.attempts == GENAI_ATTEMPTS == 1


def _gemini_client(sent, replies):
    """A google-genai client whose models reply in turn: an exception, or a text."""
    from types import SimpleNamespace

    from google.genai import types

    async def generate_content_stream(*, model, contents, config):
        sent.append((model, config))
        reply = replies[model].pop(0)
        if isinstance(reply, Exception):
            raise reply

        async def chunks():
            yield types.GenerateContentResponse(candidates=[types.Candidate(
                content=types.Content(role="model", parts=[types.Part(text=reply)]), finish_reason="STOP")])

        return chunks()

    return SimpleNamespace(vertexai=False, aio=SimpleNamespace(models=SimpleNamespace(
        generate_content_stream=generate_content_stream)))


async def _ask(gemini) -> str:
    from livekit.agents import llm as lk_llm

    ctx = lk_llm.ChatContext()
    ctx.add_message(role="user", content="I believe it's 2500.")
    text = ""
    async with gemini.chat(chat_ctx=ctx, conn_options=_session(Settings()).conn_options.llm_conn_options) as stream:
        async for chunk in stream:
            text += (chunk.delta.content or "") if chunk.delta else ""
    return text


async def test_a_slow_model_is_replaced_by_the_other_for_the_rest_of_the_call():
    import httpx

    primary, other = "gemini-3.5-flash-lite", "gemini-2.5-flash"
    sent = []
    client = _gemini_client(sent, {
        primary: [httpx.ReadTimeout(""), "recovered", "recovered"],
        other: ["Thank you, 2500.", "Goodbye."]})
    gemini = build_llm(Settings(google_api_key="test-key"), primary)
    for one in gemini._llm_instances:
        one._client = client
    assert await _ask(gemini) == "Thank you, 2500."
    assert [model for model, _ in sent[:2]] == [primary, other]
    assert all(config.http_options.timeout == 4000 for _, config in sent[:2])
    assert all(config.http_options.retry_options.attempts == 1 for _, config in sent[:2])
    assert await _ask(gemini) == "Goodbye."  # still the other model: a switch back mid-call helps nobody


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
