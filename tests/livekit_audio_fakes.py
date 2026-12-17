"""A whole LiveKit voice call without a network or a model: scripted caller speech, fake VAD, the real WhisperSTT on
a slow fake Whisper model, a fake voice and a speaker that plays in (shortened) real time and can be interrupted.
For the turn-taking bugs of Saif's live calls on 2026-12-14, which text mode cannot show.

Times are scaled down about five times: the agent speaks 100 characters a second, Whisper takes what the test says."""

import asyncio
import time
from types import SimpleNamespace

import numpy as np
from livekit import rtc
from livekit.agents import AgentSession, stt, tts, utils
from livekit.agents import vad as lk_vad
from livekit.agents.tokenize import basic
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN
from livekit.agents.vad import VADEvent, VADEventType
from livekit.agents.voice import io

from livekit_fakes import NOW, RecordingHooks, ScriptedLLM
from order_agent.controller.session import CallSession
from order_agent.heads.livekit.agent import JobAgent
from order_agent.heads.livekit.bridge import SessionBridge
from order_agent.heads.livekit.hooks import LiveKitHooks
from order_agent.heads.livekit.local_stt import WhisperSTT
from order_agent.heads.livekit.stt_chain import RecogniserChain

RATE = 16000
FRAME_SECS = 0.01
SECS_PER_CHAR = 0.01


class Caller(io.AudioInput):
    """The microphone: silence, except while ``say`` speaks (its samples are 1000)."""

    def __init__(self) -> None:
        super().__init__(label="caller")
        self._until = 0.0
        self._next = time.monotonic()
        self._attached = True

    def on_attached(self) -> None:
        self._attached = True

    def on_detached(self) -> None:  # as LiveKit's: its frames are dropped from now on
        self._attached = False

    async def __anext__(self) -> rtc.AudioFrame:
        while True:
            self._next += FRAME_SECS
            await asyncio.sleep(max(0.0, self._next - time.monotonic()))
            if self._attached:
                break
        level = 1000 if time.monotonic() < self._until else 0
        data = np.full(int(RATE * FRAME_SECS), level, np.int16)
        return rtc.AudioFrame(data=data.tobytes(), sample_rate=RATE, num_channels=1, samples_per_channel=len(data))

    async def say(self, secs: float) -> None:
        """Speak for ``secs`` (what Whisper makes of it is the SlowWhisper script's next answer)."""
        self._until = time.monotonic() + secs
        await asyncio.sleep(secs)


class SlowWhisper:
    """faster-whisper's transcribe shape: each segment's answer is the next (text, secs to recognise it)."""

    def __init__(self, *answers: tuple[str, float]) -> None:
        self.answers = list(answers)

    def transcribe(self, _samples, **_kwargs):
        text, secs = self.answers.pop(0) if self.answers else ("", 0.0)
        time.sleep(secs)  # called in a worker thread, as Whisper is
        return iter([SimpleNamespace(text=text, no_speech_prob=0.1, avg_logprob=-0.2, start=0.0, end=1.0)]), None


class FakeGateway(stt.STT):
    """A streaming recogniser for the gateway's place (spec 013), with no network: the test sends its events
    (``interim``, ``final``, ``usage``) to the open stream, or it fails (``fail``: the error each stream raises)."""

    def __init__(self, fail: Exception | None = None) -> None:
        super().__init__(capabilities=stt.STTCapabilities(streaming=True, interim_results=True))
        self.fail = fail
        self.streams: list[_GatewayStream] = []

    @property
    def model(self) -> str:
        return "fake-nova"

    @property
    def provider(self) -> str:
        return "fake"

    async def _recognize_impl(self, buffer, *, language=None, conn_options=None):  # pragma: no cover
        raise NotImplementedError

    def stream(self, *, language=NOT_GIVEN, conn_options=DEFAULT_API_CONNECT_OPTIONS):
        self.streams.append(_GatewayStream(self, conn_options))
        return self.streams[-1]

    def send(self, kind: stt.SpeechEventType, text: str = "") -> None:
        data = [stt.SpeechData(language="en", text=text)] if text else []
        self.streams[-1]._event_ch.send_nowait(stt.SpeechEvent(type=kind, alternatives=data))

    def interim(self, text: str) -> None:
        self.send(stt.SpeechEventType.INTERIM_TRANSCRIPT, text)

    def final(self, text: str) -> None:
        self.send(stt.SpeechEventType.FINAL_TRANSCRIPT, text)

    def usage(self, secs: float) -> None:
        self.streams[-1]._event_ch.send_nowait(stt.SpeechEvent(
            type=stt.SpeechEventType.RECOGNITION_USAGE, recognition_usage=stt.RecognitionUsage(audio_duration=secs)))


class _GatewayStream(stt.RecognizeStream):
    def __init__(self, gateway: FakeGateway, conn_options) -> None:
        super().__init__(stt=gateway, conn_options=conn_options)
        self._gateway = gateway
        self._drop = asyncio.Event()
        self._drop_error: Exception | None = None

    def drop(self, error: Exception) -> None:
        """The connection fails now, in the middle of the call (once: a retry connects again)."""
        self._drop_error = error
        self._drop.set()

    async def _run(self) -> None:
        if self._gateway.fail is not None:
            raise self._gateway.fail

        async def drain() -> None:  # audio is not looked at: the test sends the events
            async for _ in self._input_ch:
                pass

        tasks = [asyncio.ensure_future(drain()), asyncio.ensure_future(self._drop.wait())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if self._drop.is_set():
                error, self._drop_error = self._drop_error, None
                self._drop.clear()
                raise error
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


class _VAD(lk_vad.VAD):
    """Speech after 30 ms of it, its end after 60 ms of silence."""

    def __init__(self) -> None:
        super().__init__(capabilities=lk_vad.VADCapabilities(update_interval=FRAME_SECS))

    def stream(self):
        return _VADStream(self)


class _VADStream(lk_vad.VADStream):
    async def _main_task(self) -> None:
        speaking, speech, silence, frames, index = False, 0.0, 0.0, [], 0

        def send(kind) -> None:
            self._event_ch.send_nowait(VADEvent(
                type=kind, samples_index=index, timestamp=time.time(), speech_duration=speech if speaking else 0.0,
                silence_duration=silence, frames=list(frames) if kind is not VADEventType.INFERENCE_DONE else [],
                speaking=speaking, raw_accumulated_silence=silence, raw_accumulated_speech=speech))

        async for frame in self._input_ch:
            if isinstance(frame, self._FlushSentinel):
                speaking, speech, silence, frames = False, 0.0, 0.0, []
                continue
            index += frame.samples_per_channel
            if np.frombuffer(frame.data, np.int16)[0]:
                speech, silence = speech + FRAME_SECS, 0.0
                frames.append(frame)
                if not speaking and speech >= 0.03:
                    speaking = True
                    send(VADEventType.START_OF_SPEECH)
            else:
                silence += FRAME_SECS
                if speaking and silence >= 0.06:
                    send(VADEventType.END_OF_SPEECH)
                    speaking, speech, frames = False, 0.0, []
                elif not speaking:
                    speech, frames = 0.0, []
            send(VADEventType.INFERENCE_DONE)


class _Voice(tts.TTS):
    """Audio as long as the text; its samples carry the number of the text, so the speaker knows what it plays."""

    def __init__(self) -> None:
        super().__init__(capabilities=tts.TTSCapabilities(streaming=False), sample_rate=RATE, num_channels=1)
        self.texts: list[str] = [""]

    def synthesize(self, text, *, conn_options=DEFAULT_API_CONNECT_OPTIONS):
        self.texts.append(text)
        return _VoiceStream(tts=self, input_text=text, conn_options=conn_options, number=len(self.texts) - 1)


class _VoiceStream(tts.ChunkedStream):
    def __init__(self, *, number, **kwargs) -> None:
        super().__init__(**kwargs)
        self._number = number

    async def _run(self, output_emitter) -> None:
        output_emitter.initialize(request_id=utils.shortuuid(), sample_rate=RATE, num_channels=1, mime_type="audio/pcm")
        output_emitter.push(np.full(int(RATE * SECS_PER_CHAR * len(self._input_text)), self._number, np.int16).tobytes())
        output_emitter.flush()


class Speaker(io.AudioOutput):
    """Plays each segment in real time; pause, resume and clear as a phone line does. ``heard`` is what came out of
    it: each segment's text, cut at the last whole word that was played."""

    def __init__(self, voice: _Voice) -> None:
        super().__init__(label="speaker", capabilities=io.AudioOutputCapabilities(pause=True), sample_rate=RATE)
        self._voice = voice
        self.heard: list[str] = []
        self.started_at: list[float] = []
        self._secs = self._played = 0.0
        self._number = 0
        self._paused = False
        self._flushed = False
        self._task: asyncio.Task | None = None

    async def capture_frame(self, frame) -> None:
        if self._task is not None and self._flushed:
            await asyncio.wait({self._task})  # the segment before is still playing
        await super().capture_frame(frame)
        if self._task is None or self._task.done():
            self._secs = self._played = 0.0
            self._number, self._flushed = 0, False
            self._task = asyncio.ensure_future(self._play())
        self._number = self._number or int(np.frombuffer(frame.data, np.int16)[0])
        self._secs += frame.duration

    async def _play(self) -> None:
        interrupted, last, started = False, time.monotonic(), False
        try:
            while not (self._flushed and self._played >= self._secs):
                await asyncio.sleep(0.005)
                now = time.monotonic()
                if not self._paused and self._played < self._secs:
                    if not started:
                        started = True
                        self.started_at.append(now)
                        self.on_playback_started(created_at=time.time())
                    self._played = min(self._secs, self._played + now - last)
                last = now
        except asyncio.CancelledError:
            interrupted = True
        text = self._voice.texts[self._number]
        if interrupted and self._played < self._secs:
            text = text[:int(self._played / SECS_PER_CHAR)].rpartition(" ")[0]
        if text:
            self.heard.append(text)
        self.on_playback_finished(playback_position=self._played, interrupted=interrupted, synchronized_transcript=text)

    def flush(self) -> None:
        super().flush()
        self._flushed = True

    def clear_buffer(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()

    def pause(self) -> None:
        self._paused = True

    def resume(self) -> None:
        self._paused = False


class VoiceCall:
    """One call of a job over the fakes. ``whisper`` and ``llm`` are the scripts. ``live_hooks``: the LiveKit head's own
    hooks (the call really hangs up) instead of recording ones."""

    def __init__(self, job, tmp_path, *, whisper=(), llm=(), live_hooks=False, gateway=None, **agent_options) -> None:
        self.job = job
        self.call = CallSession(job, reports_dir=tmp_path, now=NOW, hooks=None if live_hooks else RecordingHooks())
        self._live_hooks = live_hooks
        self.opening_sound = None
        self.closed = False
        self.llm = ScriptedLLM(llm)
        self.caller, self.voice = Caller(), _Voice()
        self.speaker = Speaker(self.voice)
        self.stt = WhisperSTT(model=SlowWhisper(*whisper))
        self.gateway = gateway  # a FakeGateway: the session's recogniser is then the chain of it and Whisper (spec 013)
        if gateway is not None:
            self.stt = RecogniserChain(gateway, self.stt, vad=_VAD())
        self.agent = JobAgent(self.call, acknowledge=False, **agent_options)
        self.session = AgentSession(
            stt=self.stt, vad=_VAD(), llm=self.llm,
            tts=tts.StreamAdapter(tts=self.voice, sentence_tokenizer=basic.SentenceTokenizer()),
            turn_handling={"turn_detection": "vad", "endpointing": {"min_delay": 0.05, "max_delay": 0.3},
                           "interruption": {"mode": "vad", "min_duration": 0.1, "resume_false_interruption": True,
                                            "false_interruption_timeout": 0.5},
                           "preemptive_generation": {"enabled": True, "preemptive_tts": False}},
            max_tool_steps=10, user_away_timeout=None, aec_warmup_duration=None)
        self.session.input.audio = self.caller
        self.session.output.audio = self.speaker

    async def __aenter__(self):
        SessionBridge(self.call).attach(self.session)
        self.session.on("close", lambda _ev: setattr(self, "closed", True))
        if self._live_hooks:
            self.call.attach_hooks(LiveKitHooks(self.session, self.agent, opening_sound=self.opening_sound))
        await self.session.start(self.agent)
        return self

    async def __aexit__(self, *_exc) -> None:
        await self.session.aclose()

    def lines(self) -> list[tuple[str, str]]:
        return [(line.role, line.text) for line in self.call.transcript]

    async def until(self, condition, timeout: float = 8.0) -> None:
        end = time.monotonic() + timeout
        while not condition():
            assert time.monotonic() < end, f"timed out; transcript: {self.lines()}; heard: {self.speaker.heard}"
            await asyncio.sleep(0.01)
