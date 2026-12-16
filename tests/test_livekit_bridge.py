"""The LiveKit bridge: each AgentSession event becomes one CallSession call, with no conversation state of its own
(spec 011 T041, contracts/job-interface.md table, research R4/R5)."""

import asyncio

import pytest
from livekit import rtc
from livekit.agents import AgentSession, llm
from livekit.agents.llm import ChatMessage, FunctionCall, FunctionCallOutput
from livekit.agents.voice.events import (
    AgentStateChangedEvent,
    CloseEvent,
    CloseReason,
    ConversationItemAddedEvent,
    ErrorEvent,
    UserStateChangedEvent,
)

from livekit_fakes import NOW, FakeJob, RecordingHooks, ScriptedLLM, call, settle, text, written_reports
from order_agent.controller.job import Opening
from order_agent.controller.session import CallSession
from order_agent.heads.livekit.agent import JobAgent
from order_agent.heads.livekit.bridge import SessionBridge
from order_agent.heads.livekit.hooks import LiveKitHooks


async def _no_sleep(_secs):
    return None


class SpyCall(CallSession):
    """A real CallSession that records each event the head reports, in order."""

    def __init__(self, job, tmp_path, hooks=None, **kwargs):
        self.log: list[tuple] = []
        super().__init__(job, reports_dir=tmp_path, now=NOW, hooks=hooks, sleep=_no_sleep, **kwargs)

    def channel_opened(self):
        self.log.append(("channel_opened",))
        super().channel_opened()

    def restaurant_spoke(self, text=None):
        self.log.append(("restaurant_spoke",))
        super().restaurant_spoke(text)

    def add_line(self, role, text):
        self.log.append(("add_line", role, text))
        super().add_line(role, text)

    def llm_turn_started(self):
        self.log.append(("llm_turn_started",))
        super().llm_turn_started()

    def function_calls_started(self):
        self.log.append(("function_calls_started",))
        super().function_calls_started()

    def llm_turn_ended(self, content, interrupted=False):
        self.log.append(("llm_turn_ended", content, interrupted))
        return super().llm_turn_ended(content, interrupted)

    async def perform(self, tool, arguments, reply=None):
        self.log.append(("perform", tool, dict(arguments or {})))
        return await super().perform(tool, arguments, reply)

    def agent_speaking(self, text):
        self.log.append(("agent_speaking", text))
        super().agent_speaking(text)

    def agent_played(self, text):
        self.log.append(("agent_played", text))
        super().agent_played(text)

    async def drop(self):
        self.log.append(("drop",))
        return await super().drop()


class FakeLKSession(rtc.EventEmitter):
    """The events and the two calls the bridge uses on an AgentSession."""

    def __init__(self):
        super().__init__()
        self.said: list[tuple[str, dict]] = []

    def say(self, text, **kwargs):
        self.said.append((text, kwargs))


class FakeHandle:
    def __init__(self, items, interrupted=False, scheduled=True):
        self.chat_items = items
        self.interrupted = interrupted
        self.scheduled = scheduled
        self.callbacks = []

    def add_done_callback(self, cb):
        self.callbacks.append(cb)

    def finish(self):
        for cb in self.callbacks:
            cb(self)


class SpeechCreated:  # the fields of SpeechCreatedEvent the bridge reads
    def __init__(self, handle, source="generate_reply"):
        self.speech_handle, self.source, self.user_initiated = handle, source, False


def _msg(gen, content, role="assistant", interrupted=False):
    return ChatMessage(id=gen, role=role, content=[content], interrupted=interrupted)


def _fcall(gen, n=0, name="set_price"):
    return FunctionCall(id=f"{gen}/fnc_{n}", call_id=f"{gen}-c{n}", name=name, arguments="{}")


def _fout(gen, n=0, reply_required=True):
    return FunctionCallOutput(call_id=f"{gen}-c{n}", name="set_price", output="{}", is_error=False,
                              reply_required=reply_required)


def _bridge(tmp_path, *, text_mode=False, job=None, hooks=None):
    spy = SpyCall(job or FakeJob(), tmp_path, hooks=hooks or RecordingHooks())
    lk = FakeLKSession()
    hangups = []

    async def hangup():
        hangups.append(list(spy.log))

    bridge = SessionBridge(spy, text_mode=text_mode, hangup=hangup)
    bridge.attach(lk)
    return spy, lk, bridge, hangups


def _row_channel_up(spy, lk, bridge):
    bridge.channel_up()
    return [("channel_opened",)]


def _row_caller_turn_starts(spy, lk, bridge):
    lk.emit("user_state_changed", UserStateChangedEvent(old_state="listening", new_state="speaking"))
    lk.emit("user_state_changed", UserStateChangedEvent(old_state="speaking", new_state="listening"))
    return [("restaurant_spoke",)]


def _row_caller_line_final(spy, lk, bridge):
    lk.emit("conversation_item_added", ConversationItemAddedEvent(item=_msg("u1", "Biryani is 900.", role="user")))
    return [("add_line", "restaurant", "Biryani is 900.")]


def _row_agent_generation_starts(spy, lk, bridge):
    lk.emit("agent_state_changed", AgentStateChangedEvent(old_state="listening", new_state="thinking"))
    lk.emit("agent_state_changed", AgentStateChangedEvent(old_state="thinking", new_state="speaking"))
    return [("llm_turn_started",)]


def _row_agent_generation_ends(spy, lk, bridge):
    handle = FakeHandle([_fcall("g1"), _fout("g1"), _msg("g1", "Let me note that."), _msg("g2", "Noted, thanks.")])
    lk.emit("speech_created", SpeechCreated(handle))
    lk.emit("speech_created", SpeechCreated(FakeHandle([_msg("s1", "Okay.")]), source="say"))  # not a generation
    discarded = FakeHandle([], interrupted=True, scheduled=False)  # a preemptive generation LiveKit threw away
    lk.emit("speech_created", SpeechCreated(discarded))
    discarded.finish()
    handle.finish()
    # batch 5 review: a later step's start is reported live (function_tools_executed), not replayed here
    return [("function_calls_started",), ("llm_turn_ended", "Let me note that.", False),
            ("add_line", "agent", "Let me note that."),
            ("llm_turn_ended", "Noted, thanks.", False), ("add_line", "agent", "Noted, thanks.")]


def _row_next_step_starts(spy, lk, bridge):
    lk.emit("function_tools_executed", object())  # a tool round finished: the next generation step starts now
    return [("llm_turn_started",)]


def _row_channel_closed(spy, lk, bridge):
    lk.emit("close", CloseEvent(reason=CloseReason.PARTICIPANT_DISCONNECTED))
    return [("drop",)]


@pytest.mark.parametrize("row", [_row_channel_up, _row_caller_turn_starts, _row_caller_line_final,
                                 _row_agent_generation_starts, _row_agent_generation_ends, _row_next_step_starts,
                                 _row_channel_closed],
                         ids=lambda f: f.__name__[5:])
async def test_events_map_to_call_session(tmp_path, monkeypatch, row):
    written_reports(monkeypatch)
    spy, lk, bridge, _ = _bridge(tmp_path)
    expected = row(spy, lk, bridge)
    await settle()
    assert [e for e in spy.log if e[0] != "add_line" or e in expected] == expected


async def test_events_map_to_call_session_in_text_mode_and_through_the_agent(tmp_path, monkeypatch):
    """The text-mode row (a caller turn starts before each user item) and the rows the agent itself reports
    (tools called, tool call, sentence about to be spoken), on a real text-mode AgentSession."""
    written_reports(monkeypatch)
    spy = SpyCall(FakeJob(), tmp_path, hooks=RecordingHooks())
    agent = JobAgent(spy, acknowledge=False)
    lk = AgentSession(llm=ScriptedLLM([(0, [call("set_price", {"price": 900})]), (0, [text("Noted. Thanks.")])]),
                      max_tool_steps=10)
    SessionBridge(spy, text_mode=True).attach(lk)
    await lk.start(agent)
    await lk.run(user_input="Biryani is 900.")
    await settle()
    assert spy.log == [
        ("restaurant_spoke",), ("add_line", "restaurant", "Biryani is 900."),
        ("llm_turn_started",),
        ("function_calls_started",), ("perform", "set_price", {"price": 900}),
        ("llm_turn_started",),  # live, when the tool round is done and the follow-up step starts
        ("agent_speaking", "Noted."), ("agent_speaking", "Thanks."),
        ("agent_played", "Noted."), ("agent_played", "Thanks."),  # the words the caller could hear
        ("function_calls_started",), ("llm_turn_ended", "", False),
        ("llm_turn_ended", "Noted. Thanks.", False), ("add_line", "agent", "Noted. Thanks."),
    ]
    await lk.aclose()


async def test_tool_only_step_then_empty_followup_is_nudged(tmp_path, monkeypatch):
    written_reports(monkeypatch)
    hooks = RecordingHooks()
    spy = SpyCall(FakeJob(), tmp_path, hooks=hooks)
    agent = JobAgent(spy, acknowledge=False)
    lk = AgentSession(llm=ScriptedLLM([(0, [call("set_price", {"price": 900})]), (0, [])]), max_tool_steps=10)
    SessionBridge(spy, text_mode=True).attach(lk)
    await lk.start(agent)
    await lk.run(user_input="Biryani is 900.")
    await settle()
    ends = [e for e in spy.log if e[0] == "llm_turn_ended"]
    assert ends == [("llm_turn_ended", "", False), ("llm_turn_ended", "", False)]  # the tool step, the empty follow-up
    assert hooks.log == [("inject", "Say something.")]  # only the empty follow-up is nudged
    await lk.aclose()


async def test_interrupted_reply_recorded_as_played(tmp_path, monkeypatch):
    written_reports(monkeypatch)
    hooks = RecordingHooks()
    spy, lk, bridge, _ = _bridge(tmp_path, hooks=hooks)
    handle = FakeHandle([_msg("g1", "Your total is Rs 1,9", interrupted=True)], interrupted=True)
    lk.emit("speech_created", SpeechCreated(handle))
    handle.finish()
    await settle()
    assert ("llm_turn_ended", "Your total is Rs 1,9", True) in spy.log
    assert spy.transcript[-1].role == "agent" and spy.transcript[-1].text == "Your total is Rs 1,9"
    assert hooks.log == []  # an interrupted turn is never nudged

    handle = FakeHandle([], interrupted=True)  # cut before any text was played
    lk.emit("speech_created", SpeechCreated(handle))
    handle.finish()
    await settle()
    assert spy.log[-1] == ("llm_turn_ended", "", True) and hooks.log == []


async def test_unrecoverable_llm_error_says_unavailable_line_then_drops(tmp_path, monkeypatch):
    reports = written_reports(monkeypatch)
    job = FakeJob()
    spy, lk, bridge, hangups = _bridge(tmp_path, job=job)
    recoverable = llm.LLMError(timestamp=0.0, label="google", error=RuntimeError("429"), recoverable=True)
    lk.emit("error", ErrorEvent(error=recoverable, source=None))
    await settle()
    assert lk.said == [] and reports == []  # LiveKit retries a recoverable error itself
    final = llm.LLMError(timestamp=0.0, label="google", error=RuntimeError("quota"), recoverable=False)
    lk.emit("error", ErrorEvent(error=final, source=None))
    lk.emit("error", ErrorEvent(error=final, source=None))  # LiveKit may report it again: said once
    await settle()
    assert lk.said == [(job.unavailable_line, {"add_to_chat_ctx": False, "allow_interruptions": False})]
    assert [r.outcome for r in reports] == ["call_dropped"]
    assert reports[0].transcript[-1].text == job.unavailable_line
    assert len(hangups) == 1 and ("drop",) in hangups[0]  # the report is written before the hang-up


async def test_silent_caller_gets_opening_and_nudges(tmp_path, monkeypatch):
    written_reports(monkeypatch)
    job = FakeJob()
    job.opening = Opening(0.0, "Nobody has spoken yet. Open the call.")
    spy = SpyCall(job, tmp_path)
    agent = JobAgent(spy, acknowledge=False)
    fake = ScriptedLLM([(0, []), (0, []), (0, [])])  # the LLM keeps answering with nothing
    lk = AgentSession(llm=fake, max_tool_steps=10)
    bridge = SessionBridge(spy, text_mode=True)
    bridge.attach(lk)
    await lk.start(agent)
    spy.attach_hooks(LiveKitHooks(lk, agent))
    bridge.channel_up()
    for _ in range(20):
        await asyncio.sleep(0.02)
    developer = [i.text_content for i in fake.requests[-1][0].items if i.type == "message" and i.role == "developer"]
    assert developer == ["Nobody has spoken yet. Open the call.", "Say something.", "Say something."]
    assert len(fake.requests) == 3  # the opening, then at most two nudges in a row
    await lk.aclose()


async def test_caller_speaking_during_a_follow_up_step_is_not_nudged(tmp_path, monkeypatch):
    """Batch 5 review: replaying a step's start when the speech is done would forget that the caller spoke during
    the step, and an empty follow-up to a tool round would get a spurious nudge."""
    written_reports(monkeypatch)
    hooks = RecordingHooks()
    spy, lk, bridge, _ = _bridge(tmp_path, hooks=hooks)
    bridge.channel_up()
    lk.emit("agent_state_changed", AgentStateChangedEvent(old_state="listening", new_state="thinking"))
    spy.function_calls_started()
    lk.emit("function_tools_executed", object())
    lk.emit("user_state_changed", UserStateChangedEvent(old_state="listening", new_state="speaking"))  # mid-step
    handle = FakeHandle([_fcall("g1"), _fout("g1")])  # tool-only step, then an empty follow-up
    lk.emit("speech_created", SpeechCreated(handle))
    handle.finish()
    await settle()
    assert [e for e in hooks.log if e[0] == "inject" and e[1] == spy.nudge_text] == []


async def test_a_phone_that_was_never_connected_leaves_no_report(tmp_path, monkeypatch):
    """Spec 012 review M1: the session was there already, but nobody has talked."""
    reports = written_reports(monkeypatch)
    lk = FakeLKSession()
    bridge = SessionBridge(CallSession(FakeJob(), reports_dir=tmp_path, now=NOW))
    bridge.attach(lk)
    bridge.answered = False
    lk.emit("close", CloseEvent(reason=CloseReason.PARTICIPANT_DISCONNECTED))
    await settle()
    assert reports == []


async def test_an_llm_error_while_the_agent_is_away_is_not_the_calls_end(tmp_path, monkeypatch):
    """Spec 012 review I2: "I can't answer questions right now" would be said to the caller and to the staff member."""
    reports = written_reports(monkeypatch)
    lk, hung_up = FakeLKSession(), []

    async def hangup():
        hung_up.append(True)

    bridge = SessionBridge(CallSession(FakeJob(), reports_dir=tmp_path, now=NOW), hangup=hangup)
    bridge.attach(lk)
    bridge.away = lambda: True
    error = ErrorEvent(error=llm.LLMError(timestamp=0.0, label="x", error=RuntimeError("503"), recoverable=False), source=None)
    lk.emit("error", error)
    await settle()
    assert reports == [] and hung_up == []
    bridge.away = lambda: False
    lk.emit("error", error)  # back in the conversation: an error is an error again
    await settle()
    assert len(reports) == 1 and hung_up == [True]
