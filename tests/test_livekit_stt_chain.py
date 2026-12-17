"""spec 013 T003-T005: Deepgram first, Whisper second, with fakes for the gateway (no network, no model)."""

import asyncio
import time

import numpy as np
import pytest
from livekit import rtc
from livekit.agents import inference, stt
from livekit.agents.stt import StreamAdapter
from loguru import logger

from livekit_audio_fakes import FakeGateway, SlowWhisper, VoiceCall, _VAD
from livekit_fakes import FakeJob
from order_agent.config import Settings
from order_agent.heads.livekit.local_stt import WhisperSTT
from order_agent.heads.livekit.session_factory import SpeechModels, build_stt
from order_agent.heads.livekit.stt_chain import RecogniserChain


@pytest.fixture
def logged():
    lines = []
    sink = logger.add(lambda m: lines.append((m.record["level"].name, m.record["message"])), level="DEBUG")
    yield lines
    logger.remove(sink)


def _chain(gateway=None, *whisper):
    return RecogniserChain(gateway or FakeGateway(), WhisperSTT(model=SlowWhisper(*whisper)), vad=_VAD())


def _final(text):
    return stt.SpeechEvent(type=stt.SpeechEventType.FINAL_TRANSCRIPT, alternatives=[stt.SpeechData(language="en", text=text)])


def _interim(text):
    return stt.SpeechEvent(type=stt.SpeechEventType.INTERIM_TRANSCRIPT, alternatives=[stt.SpeechData(language="en", text=text)])


def _frame(level=1000, secs=0.01):
    data = np.full(int(16000 * secs), level, np.int16)
    return rtc.AudioFrame(data=data.tobytes(), sample_rate=16000, num_channels=1, samples_per_channel=len(data))


# --- build_stt (T003)


class _Models(SpeechModels):
    pass


def _models():
    return SpeechModels(whisper=object(), kokoro=object(), vad=_VAD())


def test_local_is_whisper_alone_as_before():
    s = build_stt(Settings(), FakeJob(), _models())
    assert isinstance(s, WhisperSTT) and s._hint == FakeJob().stt_hint()


def test_deepgram_is_the_gateway_then_whisper_sharing_one_caller_speech(brief):
    from order_agent.jobs.restaurant_order.job import RestaurantOrderJob

    job = RestaurantOrderJob(brief, menu_names=["Chicken Tikka", "Naan (large)"])
    settings = Settings(stt="deepgram", deepgram_model="deepgram/nova-3",
                        livekit_url="wss://example.livekit.cloud", livekit_api_key="key", livekit_api_secret="secret")
    chain = build_stt(settings, job, _models())
    assert isinstance(chain, RecogniserChain) and isinstance(chain, stt.FallbackAdapter)
    gateway, second = chain._stt_instances
    assert isinstance(gateway, inference.STT) and chain.gateway is gateway
    assert gateway.model == "deepgram/nova-3" and gateway._opts.language == "en"
    assert gateway._opts.extra_kwargs["keyterm"] == ["Chicken Tikka", "Naan"]  # sizes dropped, as in Whisper's hint
    assert isinstance(second, StreamAdapter) and second.wrapped_stt is chain.whisper  # streaming by the session VAD
    assert chain.whisper._hint == job.stt_hint()
    assert chain.caller_speech is chain.whisper.caller_speech
    assert chain.capabilities.streaming is True


def test_gateway_options_are_ones_the_gateway_accepts(brief):
    from livekit.agents.inference.stt import DeepgramOptions

    settings = Settings(stt="deepgram", livekit_url="wss://x", livekit_api_key="k", livekit_api_secret="s")
    chain = build_stt(settings, FakeJob(), _models())
    extra = chain.gateway._opts.extra_kwargs
    assert set(extra) <= set(DeepgramOptions.__annotations__)
    assert extra["smart_format"] is True and extra["numerals"] is True
    assert "keyterm" not in extra  # FakeJob has no hint: no key terms


def test_a_job_without_a_hint_gives_no_keyterms():
    settings = Settings(stt="deepgram", livekit_url="wss://x", livekit_api_key="k", livekit_api_secret="s")
    assert "keyterm" not in build_stt(settings, FakeJob(), _models()).gateway._opts.extra_kwargs


def test_groq_is_refused_on_livekit_in_plain_words():
    with pytest.raises(ValueError, match="ORDER_AGENT_STT=groq.*Pipecat.*local.*deepgram"):
        build_stt(Settings(stt="groq"), FakeJob(), _models())


# --- what the agent's stt_node passes on (T004)


async def test_gateway_interim_words_mean_recognising_and_final_ends_it(logged):
    chain = _chain()
    speech = chain.caller_speech
    assert not speech.pending
    chain.heard(_interim(""))  # no words yet: nothing
    assert not speech.pending
    chain.heard(_interim("the delivery"))
    assert speech.pending and speech._running == 1
    chain.heard(_interim("the delivery fee is"))
    assert speech._running == 1  # one recognition, however many interim events
    final = chain.heard(_final("The delivery fee is $6.50."))
    assert final.alternatives[0].text == "The delivery fee is 650."  # rupees, as on Whisper
    assert not speech.pending and speech.words == 1
    assert [(h.recogniser, h.text) for h in chain.transcripts] == [("deepgram", "The delivery fee is 650.")]


async def test_a_final_without_interim_words_is_one_recognition_too():
    chain = _chain()
    chain.heard(_final("Yes."))
    assert chain.caller_speech.words == 1 and not chain.caller_speech.pending
    chain.heard(_final(""))  # an empty one: done, no words
    assert chain.caller_speech.words == 1 and not chain.caller_speech._running


async def test_whisper_events_are_not_fed_twice():
    chain = _chain()
    chain._active_instance = chain._stt_instances[1]  # Whisper is the one answering
    chain.heard(_interim("x"))
    chain.heard(_final("Chicken tikka."))
    assert chain.caller_speech.words == 0  # WhisperSTT feeds it itself, from inside
    assert chain.transcripts[0].recogniser == "whisper"


async def test_a_recognition_left_open_by_the_gateway_is_closed_when_whisper_takes_over():
    chain = _chain()
    chain.heard(_interim("the fee"))
    assert chain.caller_speech.pending
    chain._active_instance = chain._stt_instances[1]
    chain.heard(_final("The fee is 150."))
    assert not chain.caller_speech.pending


async def test_stream_end_closes_an_open_recognition():
    chain = _chain()
    chain.heard(_interim("the fee"))
    chain.stream_ended()
    assert not chain.caller_speech.pending


# --- fallback (T005)


async def _speak_through(chain, secs=0.3):
    """Push a spoken stretch then silence through the chain's stream; the events that came out, with the stream."""
    stream = chain.stream()
    await asyncio.sleep(0.2)  # the gateway has failed and Whisper's stream is up, as it is by the time anybody speaks
    for _ in range(int(secs / 0.01)):
        stream.push_frame(_frame(1000))
    for _ in range(20):
        stream.push_frame(_frame(0))
    stream.end_input()
    events = []

    async def read():
        async for ev in stream:
            events.append(ev)

    await asyncio.wait_for(read(), 10)
    return events


async def test_a_failing_gateway_moves_to_whisper_and_the_reason_is_logged(logged):
    from livekit.agents import APIConnectionError

    gateway = FakeGateway(fail=APIConnectionError("credit used up (429)"))
    chain = _chain(gateway, ("Chicken tikka, please.", 0.0))
    events = await _speak_through(chain)
    finals = [e.alternatives[0].text for e in events if e.type == stt.SpeechEventType.FINAL_TRANSCRIPT]
    assert finals == ["Chicken tikka, please."]  # Whisper answered the same call
    warnings = [m for level, m in logged if level == "WARNING" and "moved from deepgram to local Whisper" in m]
    assert len(warnings) == 1 and "credit used up (429)" in warnings[0]
    assert chain.caller_speech.words == 1  # Whisper fed CallerSpeech itself
    for event in events:
        chain.heard(event)
    assert [h.recogniser for h in chain.transcripts] == ["whisper"]
    await chain.aclose()


async def test_a_refusing_gateway_with_a_plain_error_is_logged_too(logged):
    chain = _chain(FakeGateway(fail=RuntimeError("model not found")), ("Hello.", 0.0))
    await _speak_through(chain)
    assert any("moved from deepgram to local Whisper" in m and "model not found" in m for level, m in logged
               if level == "WARNING")
    await chain.aclose()


async def test_the_gateway_audio_seconds_are_added_up_for_the_end_of_call_line():
    gateway = FakeGateway()
    chain = _chain(gateway)
    stream = chain.stream()
    stream.push_frame(_frame())
    await asyncio.sleep(0.05)
    gateway.usage(3.5)
    gateway.usage(2.0)
    gateway.final("Hello.")
    got = []
    async for ev in stream:
        got.append(ev)
        if ev.type == stt.SpeechEventType.FINAL_TRANSCRIPT:
            break
    await asyncio.sleep(0.05)
    assert chain.gateway_secs == pytest.approx(5.5)
    assert chain.usage_line() == "Deepgram used 5.5 s of audio (gateway)"
    await stream.aclose()
    await chain.aclose()


# --- a whole call with the chain (T004)


async def test_a_call_hears_the_gateway_and_holds_for_its_interim_words(tmp_path, monkeypatch):
    from livekit_fakes import written_reports

    written_reports(monkeypatch)
    async with VoiceCall(FakeJob(), tmp_path, gateway=FakeGateway(), llm=[(0.0, [])]) as c:
        assert c.session.stt is c.stt and c.agent._speech is c.stt.caller_speech
        await c.until(lambda: c.gateway.streams)
        await c.caller.say(0.2)
        c.gateway.interim("the delivery")
        await c.until(lambda: c.stt.caller_speech.pending)
        c.gateway.final("The delivery fee is $6.50.")
        await c.until(lambda: ("restaurant", "The delivery fee is 650.") in c.lines())
        assert not c.stt.caller_speech.pending and c.stt.caller_speech.words == 1
        assert [h.recogniser for h in c.stt.transcripts] == ["deepgram"]


# --- the end-of-call line (T005, FR-005)


def _wired(tmp_path, monkeypatch, settings):
    from types import SimpleNamespace

    from livekit_fakes import NOW, written_reports
    from order_agent.controller.session import CallSession
    from order_agent.heads.livekit.live_session import LiveParts, wire

    written_reports(monkeypatch)
    ctx = SimpleNamespace(room=SimpleNamespace(local_participant=None), shutdown=lambda reason="": None,
                          delete_room=lambda: asyncio.sleep(0))
    call = CallSession(FakeJob(), reports_dir=tmp_path, now=NOW)
    return wire(ctx, call, settings, LiveParts(models=_models(), model="gemini-2.5-flash"))


async def test_the_call_ends_with_the_gateway_seconds_in_the_log(tmp_path, monkeypatch, logged):
    settings = Settings(stt="deepgram", google_api_key="g", livekit_url="wss://x", livekit_api_key="k",
                        livekit_api_secret="s")
    live = _wired(tmp_path, monkeypatch, settings)
    live.session.stt.gateway_secs = 74.24
    live.session.emit("close", type("Closed", (), {"reason": "test"})())
    await asyncio.sleep(0)
    assert ("INFO", "Deepgram used 74.2 s of audio (gateway)") in logged


async def test_local_calls_log_no_gateway_line(tmp_path, monkeypatch, logged):
    live = _wired(tmp_path, monkeypatch, Settings(google_api_key="g"))
    live.session.emit("close", type("Closed", (), {"reason": "test"})())
    await asyncio.sleep(0)
    assert not any("Deepgram used" in m for _, m in logged)


async def test_the_saved_audio_is_finished_when_the_call_closes(tmp_path, monkeypatch):
    import wave

    settings = Settings(google_api_key="g", save_audio=tmp_path / "audio")
    live = _wired(tmp_path, monkeypatch, settings)
    live.agent._recording.push(_frame())
    live.session.emit("close", type("Closed", (), {"reason": "test"})())
    (wav,) = (tmp_path / "audio").glob("*.wav")
    with wave.open(str(wav)) as w:  # the header is written on close: a file still open cannot be read
        assert w.getnframes() > 0
