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
    LLM_HEDGE_SECS,
    LLM_REFUSED_SECS,
    LLM_WAIT_LINE,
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
    # Off since 2026-12-25 (changed test, reason): a reply started before the caller has finished is thrown away when
    # they go on, and those requests used up Gemini's per-minute quota on call 9c36b5a4.
    assert opts.preemptive_generation["enabled"] is False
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
    return [one.model for one in gemini.models]


async def test_gemini_llm_uses_pick_model_then_the_other_model():
    asked = []

    async def probe(model: str) -> bool:
        asked.append(model)
        return False  # the primary model is not usable today

    settings = Settings(google_api_key="test-key")
    model = await choose_model(settings, probe)
    assert asked == ["gemini-3.5-flash-lite"] and model == "gemini-2.5-flash"
    # Changed test (reason): a third model since 2026-12-26: both models ran out of their free daily quota (it is
    # counted per model), and the demo page could not take orders until it came back.
    assert _models(build_llm(settings, model)) == ["gemini-2.5-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
    assert _models(build_llm(settings, "gemini-3.5-flash-lite")) == [
        "gemini-3.5-flash-lite", "gemini-2.5-flash", "gemini-3.1-flash-lite"]
    same = Settings(google_api_key="test-key", fallback_model="gemini-3.5-flash-lite", third_model="")
    assert _models(build_llm(same, "gemini-3.5-flash-lite")) == ["gemini-3.5-flash-lite"]


async def test_only_the_other_model_is_the_retry():
    opts = _session(Settings()).conn_options.llm_conn_options
    assert opts.max_retry == 0 and opts.timeout == LLM_TIMEOUT_SECS
    gemini = build_llm(Settings(google_api_key="test-key"), "gemini-3.5-flash-lite")
    assert gemini.hedge_secs == LLM_HEDGE_SECS < 3 and gemini.limit_secs == LLM_TIMEOUT_SECS >= 10
    # out of quota (call 9c36b5a4): refused models are waited for within the minute, and the caller hears why
    assert gemini.refused_secs == LLM_REFUSED_SECS >= 30 and gemini.wait_line == LLM_WAIT_LINE == "One moment, please. "
    for one in gemini.models:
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
                content=types.Content(role="model", parts=[reply if isinstance(reply, types.Part)
                                                           else types.Part(text=reply)]), finish_reason="STOP")])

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


async def test_a_failed_model_is_replaced_by_the_other_for_that_request():
    import httpx

    primary, other = "gemini-3.5-flash-lite", "gemini-2.5-flash"
    sent = []
    client = _gemini_client(sent, {primary: [httpx.ReadTimeout(""), "Goodbye."], other: ["Thank you, 2500."]})
    gemini = build_llm(Settings(google_api_key="test-key"), primary)
    for one in gemini.models:
        one._client = client
    assert await _ask(gemini) == "Thank you, 2500."
    assert await _ask(gemini) == "Goodbye."
    assert [model for model, _ in sent] == [primary, other, primary]
    assert all(config.http_options.timeout == LLM_TIMEOUT_SECS * 1000 for _, config in sent)


async def test_one_model_can_go_on_after_the_others_tool_call():
    """Phone call 20261216-174201: Gemini 3.5 looked the price up, 2.5 was asked for the answer and refused (400, "missing
    a thought_signature"): each model kept the signatures of its own tool calls only. Tried on both models, both ways."""
    from google.genai import types
    from livekit.agents import llm as lk_llm

    sent = []
    # Changed test (reason): two models, as before the third model (2026-12-26); the store is shared by all of them.
    gemini = build_llm(Settings(google_api_key="test-key", third_model=""), "gemini-3.5-flash-lite")
    first, other = gemini.models
    first._client = _gemini_client(sent, {first.model: [types.Part(
        function_call=types.FunctionCall(id="c1", name="look_up", args={}), thought_signature=b"signed")]})
    contents = []

    async def generate_content_stream(*, model, contents: list, config, _seen=contents):
        _seen.extend(contents)
        raise RuntimeError("stop after the request is built")

    other._client = _gemini_client(sent, {})
    other._client.aio.models.generate_content_stream = generate_content_stream
    ctx = lk_llm.ChatContext()
    ctx.add_message(role="user", content="How much is the malai boti?")
    options = _session(Settings()).conn_options.llm_conn_options
    async with first.chat(chat_ctx=ctx, conn_options=options) as stream:
        async for _chunk in stream:
            pass
    ctx.items.append(lk_llm.FunctionCall(call_id="c1", name="look_up", arguments="{}"))
    ctx.items.append(lk_llm.FunctionCallOutput(call_id="c1", name="look_up", output="790", is_error=False))
    try:
        async with other.chat(chat_ctx=ctx, conn_options=options) as stream:
            async for _chunk in stream:
                pass
    except Exception:
        pass
    assert "signed" in repr(contents) or "c2lnbmVk" in repr(contents)


async def test_whisper_and_kokoro_by_default(monkeypatch):
    loaded = []
    monkeypatch.setattr(session_factory, "load_whisper_model", lambda name: loaded.append(("whisper", name)) or FakeWhisper())
    monkeypatch.setattr(session_factory, "load_kokoro", lambda: loaded.append(("kokoro",)) or FakeKokoro())
    monkeypatch.setattr(session_factory.silero.VAD, "load", classmethod(lambda cls: loaded.append(("vad",)) or FakeVAD()))
    models = session_factory.load_speech_models(Settings(whisper_model="small"))
    assert loaded == [("whisper", "small"), ("kokoro",), ("vad",)]  # the server preloads these once per process
    s = build_session(Settings(stt="local"), FakeJob(), models=models, llm=google.LLM(model="gemini-2.5-flash", api_key="test"))
    assert isinstance(s.stt, WhisperSTT)
    assert s.stt._hint == FakeJob().stt_hint()  # the job's hint (None for this job)
    assert isinstance(s.tts, tts.StreamAdapter) and isinstance(s.tts._wrapped_tts, KokoroTTS)
    assert isinstance(s.tts._sentence_tokenizer, ClauseTokenizer)
    assert isinstance(s.vad, FakeVAD)


def test_a_plugin_without_the_private_signature_store_still_makes_a_model(monkeypatch):
    """Spec 012 review M2: then each model keeps its own again."""

    class Bare:
        def __init__(self, *, model, **_options) -> None:
            self.model = model

    given = []
    monkeypatch.setattr(session_factory.google, "LLM", Bare)
    monkeypatch.setattr(session_factory, "HedgedLLM", lambda models, **_options: given.append(models) or "hedged")
    # Changed test (reason): two models, as before the third model (2026-12-26).
    assert build_llm(Settings(google_api_key="test-key", third_model=""), "gemini-3.5-flash-lite") == "hedged"
    assert len(given[0]) == 2


def test_the_caller_cannot_type_to_the_agent():
    """Spec 015 review: a talk-to-order page may send data (its cart's answer), but typed chat is not caller speech."""
    assert room_options().text_input is False
