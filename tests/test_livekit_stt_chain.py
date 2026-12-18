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


def _models():
    return SpeechModels(whisper=object(), kokoro=object(), vad=_VAD())


def test_local_is_whisper_alone_as_before():
    s = build_stt(Settings(stt="local"), FakeJob(), _models())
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
    terms = gateway._opts.extra_kwargs["keyterm"]
    assert terms[:2] == ["Chicken Tikka", "Naan"]  # sizes dropped, as in Whisper's hint; then the common dish words
    assert "karahi" in terms and [t.lower() for t in terms].count("chicken tikka") == 1  # no repeat of a hint name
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


async def test_audio_sent_adds_up_for_the_end_of_call_line():
    chain = _chain()
    for _ in range(300):
        chain.audio_sent(_frame(secs=0.01))
    assert chain.gateway_secs == pytest.approx(3.0)
    assert chain.usage_line() == "Deepgram used 3.0 s of audio (gateway)"


async def test_a_call_counts_the_audio_it_sent_even_when_no_final_came(tmp_path, monkeypatch):
    """Review I5: LiveKit reports the gateway's seconds only with a final transcript; a silent call reported none."""
    from livekit_fakes import written_reports

    written_reports(monkeypatch)
    async with VoiceCall(FakeJob(), tmp_path, gateway=FakeGateway(), llm=[(0.0, [])]) as c:
        await asyncio.sleep(0.6)
    assert c.stt.gateway_secs > 0.4  # every frame the microphone gave, with no transcript at all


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
    live = _wired(tmp_path, monkeypatch, Settings(google_api_key="g", stt="local"))
    live.session.emit("close", type("Closed", (), {"reason": "test"})())
    await asyncio.sleep(0)
    assert not any("Deepgram used" in m for _, m in logged)


async def test_the_saved_audio_is_finished_when_the_call_closes(tmp_path, monkeypatch):
    import wave

    settings = Settings(google_api_key="g", stt="local", save_audio=tmp_path / "audio")
    live = _wired(tmp_path, monkeypatch, settings)
    live.agent._recording.push(_frame())
    live.session.emit("close", type("Closed", (), {"reason": "test"})())
    (wav,) = (tmp_path / "audio").glob("*.wav")
    with wave.open(str(wav)) as w:  # the header's length is final only once the file is closed
        assert w.getnframes() > 0


# --- the gateway fails in the middle of the call (US2 scenario 1; review I1, I2, I6)


class _Reader:
    """Reads the chain's stream as the agent's stt_node does: every event through ``chain.heard``."""

    def __init__(self, chain):
        self.chain, self.stream, self.events = chain, chain.stream(), []
        self.task = asyncio.ensure_future(self._read())

    async def _read(self):
        async for ev in self.stream:
            self.events.append(self.chain.heard(ev))

    def say(self, secs=0.3):
        for _ in range(int(secs / 0.01)):
            self.stream.push_frame(_frame(1000))
        for _ in range(20):
            self.stream.push_frame(_frame(0))

    async def finals(self, count, timeout=5.0):
        end = time.monotonic() + timeout
        while sum(e.type == stt.SpeechEventType.FINAL_TRANSCRIPT for e in self.events) < count:
            assert time.monotonic() < end, f"timed out: {self.events}"
            await asyncio.sleep(0.01)

    async def close(self):
        self.stream.end_input()
        await asyncio.wait_for(self.task, 5)
        await self.chain.aclose()


async def test_a_brief_drop_is_retried_and_the_call_stays_on_deepgram(logged):
    from livekit.agents import APIConnectionError

    gateway = FakeGateway()
    chain = _chain(gateway, ("Whisper heard this.", 0.0))
    assert chain._max_retry_per_stt == 1  # LiveKit's default: one retry of the same recogniser first
    reader = _Reader(chain)
    await asyncio.sleep(0.1)
    gateway.streams[-1].drop(APIConnectionError("connection closed unexpectedly"))  # retryable
    await asyncio.sleep(0.5)
    gateway.final("Still Deepgram.")
    await reader.finals(1)
    assert [h.recogniser for h in chain.transcripts] == ["deepgram"]
    assert not any("moved from deepgram" in m for _, m in logged)
    await reader.close()


async def test_a_failure_in_the_middle_of_a_sentence_ends_the_recognition_and_whisper_hears_the_next(logged):
    from livekit.agents import APIConnectionError

    gateway = FakeGateway()
    chain = _chain(gateway, ("The fee is 150.", 0.0))
    reader = _Reader(chain)
    await asyncio.sleep(0.1)
    gateway.interim("the fee")
    await asyncio.sleep(0.05)
    assert chain.caller_speech.pending and chain.recogniser == "deepgram"
    started = time.monotonic()
    gateway.streams[-1].drop(APIConnectionError("credit used up", retryable=False))
    while chain.caller_speech.pending or chain.recogniser != "whisper":  # nobody waits the hold's 6 s for the words
        assert time.monotonic() - started < 1.0
        await asyncio.sleep(0.01)
    assert any("moved from deepgram to local Whisper" in m and "credit used up" in m for lvl, m in logged
               if lvl == "WARNING")
    reader.say()
    await reader.finals(1)
    assert [h.recogniser for h in chain.transcripts] == ["whisper"]
    assert chain.caller_speech.words == 1  # Whisper fed CallerSpeech itself; heard() did not feed it again
    await reader.close()


async def test_after_a_move_the_log_says_the_call_stays_on_whisper(logged):
    from livekit.agents import APIConnectionError

    gateway = FakeGateway()
    chain = _chain(gateway, ("Yes.", 0.0))
    reader = _Reader(chain)
    await asyncio.sleep(0.1)
    gateway.streams[-1].drop(APIConnectionError("gone", retryable=False))
    await asyncio.sleep(0.3)
    gateway.final("Deepgram is back.")  # the recovery stream gets a transcript
    await asyncio.sleep(0.3)
    assert ("INFO", "Speech recognition: deepgram answers again; this call stays on Whisper") in logged
    assert not any("available again" in m for _, m in logged)
    reader.say()
    await reader.finals(1)
    assert [h.recogniser for h in chain.transcripts] == ["whisper"]  # as LiveKit does not move a running stream back
    await reader.close()


async def test_the_reason_for_a_timeout_names_its_kind(logged):
    chain = _chain(FakeGateway(fail=asyncio.TimeoutError()), ("Hello.", 0.0))
    await _speak_through(chain)
    assert any("moved from deepgram to local Whisper for this call: TimeoutError" in m for lvl, m in logged
               if lvl == "WARNING")
    await chain.aclose()


# --- hearing never stops (review I3, I4)


async def test_a_failing_recording_is_switched_off_and_the_call_still_hears(tmp_path, monkeypatch, logged):
    from order_agent.heads.livekit.call_recording import CallRecording

    class Broken(CallRecording):
        def push(self, frame):
            raise OSError("disk full")

    written_reports_(monkeypatch)
    async with VoiceCall(FakeJob(), tmp_path, whisper=[("One.", 0.0), ("Two.", 0.0)], llm=[(0.0, []), (0.0, [])],
                         recording=Broken(tmp_path, "x")) as c:
        await c.caller.say(0.2)
        await c.until(lambda: ("restaurant", "One.") in c.lines())
        await c.caller.say(0.2)
        await c.until(lambda: ("restaurant", "Two.") in c.lines())
        assert c.agent._recording is None
    assert len([m for lvl, m in logged if lvl == "WARNING" and "Saving the call's audio failed" in m]) == 1


async def test_a_failing_note_is_switched_off_too(tmp_path, monkeypatch, logged):
    from order_agent.heads.livekit.call_recording import CallRecording

    class Broken(CallRecording):
        def note(self, recogniser, text):
            raise OSError("not writable")

    written_reports_(monkeypatch)
    async with VoiceCall(FakeJob(), tmp_path, whisper=[("One.", 0.0), ("Two.", 0.0)], llm=[(0.0, []), (0.0, [])],
                         recording=Broken(tmp_path, "x")) as c:
        await c.caller.say(0.2)
        await c.until(lambda: ("restaurant", "One.") in c.lines())
        await c.caller.say(0.2)
        await c.until(lambda: ("restaurant", "Two.") in c.lines())
    assert any("Saving the call's audio failed" in m for lvl, m in logged if lvl == "WARNING")


async def test_an_error_in_reading_an_event_is_logged_and_the_event_passes(tmp_path, monkeypatch, logged):
    written_reports_(monkeypatch)
    async with VoiceCall(FakeJob(), tmp_path, gateway=FakeGateway(), llm=[(0.0, []), (0.0, [])]) as c:
        real = c.stt.heard
        calls = []

        def heard(event):
            calls.append(event)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return real(event)

        c.stt.heard = heard
        await c.until(lambda: c.gateway.streams)
        await c.caller.say(0.2)
        c.gateway.final("First line.")
        await c.until(lambda: ("restaurant", "First line.") in c.lines())  # passed on although reading it failed
        await c.caller.say(0.2)
        c.gateway.final("Second line.")
        await c.until(lambda: ("restaurant", "Second line.") in c.lines())
    assert any(lvl == "ERROR" and "Reading a speech event failed" in m for lvl, m in logged)


def test_groq_is_refused_at_start_up_not_in_a_call():
    import pytest
    from order_agent.heads.livekit import server

    with pytest.raises(ValueError, match="ORDER_AGENT_STT=groq"):
        server.build_server(Settings(stt="groq", livekit_url="ws://x", livekit_api_key="k", livekit_api_secret="s" * 32))


def written_reports_(monkeypatch):
    from livekit_fakes import written_reports

    written_reports(monkeypatch)


# --- fix round 2 (re-review N1-N5)


async def test_a_retried_drop_ends_the_recognition_whose_words_died_with_the_connection(logged):
    from livekit.agents import APIConnectionError

    gateway = FakeGateway()
    chain = _chain(gateway)
    reader = _Reader(chain)
    await asyncio.sleep(0.1)
    gateway.interim("the fee")
    await asyncio.sleep(0.05)
    assert chain.caller_speech.pending
    gateway.streams[-1].drop(APIConnectionError("connection closed unexpectedly"))  # retryable: the stream reconnects
    await asyncio.sleep(0.4)
    assert not chain.caller_speech.pending  # no final will ever come for those words
    gateway.final("Still Deepgram.")
    await reader.finals(1)
    assert [h.recogniser for h in chain.transcripts] == ["deepgram"]
    await reader.close()


async def test_a_new_stream_that_starts_on_deepgram_is_heard_as_deepgram(logged):
    from livekit.agents import APIConnectionError

    gateway = FakeGateway()
    chain = _chain(gateway, ("Whisper.", 0.0))
    first = _Reader(chain)
    await asyncio.sleep(0.1)
    gateway.streams[-1].drop(APIConnectionError("gone", retryable=False))
    await asyncio.sleep(0.3)
    gateway.final("Deepgram is back.")  # the recovery stream: the gateway is available for the next stream
    await asyncio.sleep(0.3)
    assert chain.recogniser == "whisper"
    chain.stream_ended()  # the node ended (as when the pump makes a new one)
    await first.close()
    second = _Reader(chain)
    await asyncio.sleep(0.1)
    gateway.final("The fee is $1.50.")
    await second.finals(1)
    assert chain.recogniser == "deepgram" and [h.recogniser for h in chain.transcripts][-1] == "deepgram"
    assert second.events[-1].alternatives[0].text == "The fee is 150."  # as_rupees ran again
    await second.close()


async def test_seconds_are_counted_while_deepgram_is_used_or_being_tried_again_but_not_after_a_refusal():
    from livekit.agents import APIConnectionError

    refused = _chain(FakeGateway(fail=APIConnectionError("credit used up", retryable=False)), ("Hi.", 0.0))
    reader = _Reader(refused)
    await asyncio.sleep(0.4)  # moved to Whisper; the recovery stream was refused too
    refused.audio_sent(_frame(secs=1.0))
    assert refused.gateway_secs == 0.0
    await reader.close()

    gateway = FakeGateway()
    dropped = _chain(gateway, ("Hi.", 0.0))
    reader = _Reader(dropped)
    await asyncio.sleep(0.1)
    dropped.audio_sent(_frame(secs=1.0))
    gateway.streams[-1].drop(APIConnectionError("gone", retryable=False))
    await asyncio.sleep(0.3)  # moved to Whisper, a recovery stream is open on the healthy gateway
    dropped.audio_sent(_frame(secs=1.0))
    assert dropped.gateway_secs == pytest.approx(2.0)
    await reader.close()


def test_the_wav_is_closed_even_when_the_last_write_fails(tmp_path):
    import wave

    from order_agent.heads.livekit.call_recording import CallRecording

    rec = CallRecording(tmp_path, "full")
    rec.push(_frame(secs=0.5))
    first = rec._wav
    rec.push(_frame_at(48000))  # a resampler is now in use
    real = rec._write
    rec._write = lambda data: (_ for _ in ()).throw(OSError("disk full"))
    with pytest.raises(OSError):
        rec.close()
    rec._write = real
    assert rec._wav is None
    with wave.open(str(tmp_path / "full.wav")) as w:  # the header was finished: the file is readable
        assert w.getnframes() > 0
    assert first is not None


def _frame_at(rate, secs=0.1):
    data = np.full(int(rate * secs), 1000, np.int16)
    return rtc.AudioFrame(data=data.tobytes(), sample_rate=rate, num_channels=1, samples_per_channel=len(data))


async def test_seconds_are_not_counted_for_a_new_stream_while_the_gateway_is_unavailable():
    """Review S1: after a stream ends the move is forgotten, but a new stream starts on Whisper if the gateway is down."""
    from livekit.agents import APIConnectionError

    chain = _chain(FakeGateway(fail=APIConnectionError("credit used up", retryable=False)), ("Hi.", 0.0))
    reader = _Reader(chain)
    await asyncio.sleep(0.4)
    chain.stream_ended()
    await reader.close()
    chain.audio_sent(_frame(secs=1.0))
    assert chain.gateway_secs == 0.0


def test_the_start_up_line_says_which_recogniser_calls_use():
    from order_agent.heads.livekit.session_factory import recogniser_line

    assert "Deepgram" in recogniser_line(Settings(stt="deepgram")) and "credit" in recogniser_line(Settings(stt="deepgram"))
    assert recogniser_line(Settings(stt="local")) == "Speech recognition: local Whisper"
