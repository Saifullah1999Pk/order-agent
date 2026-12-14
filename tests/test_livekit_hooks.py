"""The LiveKit head's CallHooks: inject a developer message and run the LLM; hang up after the result card and the
queued speech (spec 011 T041, contracts/job-interface.md "Hooks a head provides", research R4)."""

import asyncio
import json

from livekit import rtc
from livekit.agents import AgentSession
from livekit.agents.voice.events import CloseEvent, CloseReason

from livekit_fakes import NOW, FakeJob, ScriptedLLM, TextCapture, settle, text, written_reports
from order_agent.controller.session import CallSession
from order_agent.heads.livekit.agent import JobAgent
from order_agent.heads.livekit.hooks import RESULT_TOPIC, LiveKitHooks, ResultSender


async def test_inject_appends_developer_message_and_generates_reply(tmp_path):
    call_session = CallSession(FakeJob(), reports_dir=tmp_path, now=NOW)
    agent = JobAgent(call_session, acknowledge=False)
    fake = ScriptedLLM([(0, [text("Hello, I'd like to place a delivery order.")])])
    lk = AgentSession(llm=fake)
    await lk.start(agent)
    shown = TextCapture()
    lk.output.transcription = shown
    await LiveKitHooks(lk, agent).inject("Nobody has spoken yet. Open the call.")
    for _ in range(10):
        await asyncio.sleep(0.01)
    (request,) = fake.requests
    last = [i for i in request[0].items if i.type == "message"][-1]
    assert (last.role, last.text_content) == ("developer", "Nobody has spoken yet. Open the call.")
    assert any(i.type == "message" and i.role == "developer" for i in agent.chat_ctx.items)  # kept, as on Pipecat
    assert shown.text.strip() == "Hello, I'd like to place a delivery order."
    await lk.aclose()


class FakeLKSession(rtc.EventEmitter):
    def __init__(self, log, fail=False):
        super().__init__()
        self.log, self.fail = log, fail

    def shutdown(self, *, drain=True):
        self.log.append(("shutdown", drain))
        if self.fail:
            raise RuntimeError("already closing")

        async def close_later():
            await asyncio.sleep(0)
            self.log.append(("closed",))
            self.emit("close", CloseEvent(reason=CloseReason.USER_INITIATED))

        asyncio.ensure_future(close_later())


async def test_hangup_sends_result_then_drains_then_deletes_room():
    log = []

    async def send_result():
        log.append(("result",))

    async def delete_room():
        log.append(("delete_room",))

    await LiveKitHooks(FakeLKSession(log), agent=None, send_result=send_result, delete_room=delete_room).hangup()
    assert log == [("result",), ("shutdown", True), ("closed",), ("delete_room",)]

    log.clear()

    async def failing_result():
        log.append(("result",))
        raise RuntimeError("page gone")

    hooks = LiveKitHooks(FakeLKSession(log, fail=True), agent=None, send_result=failing_result,
                         delete_room=delete_room, drain_timeout=0.05)
    await hooks.hangup()  # each step is attempted even if the one before failed
    assert log == [("result",), ("shutdown", True), ("delete_room",)]


class FakeParticipant:
    def __init__(self):
        self.sent = []

    async def send_text(self, text, *, topic=""):
        self.sent.append((json.loads(text), topic))


async def test_result_sender_sends_the_jobs_card_once(tmp_path, monkeypatch):
    written_reports(monkeypatch)
    call_session = CallSession(FakeJob(), reports_dir=tmp_path, now=NOW)
    participant = FakeParticipant()
    sender = ResultSender(participant, call_session)
    assert await sender.send() is False and participant.sent == []  # no report yet
    await call_session.finish("done", "test ended")
    assert await sender.send() is True and await sender.send() is False
    assert participant.sent == [({"type": "call_result", "outcome": "done"}, RESULT_TOPIC)]
    assert RESULT_TOPIC == "order-agent.call_result"
    await settle()


async def test_hangup_runs_once():
    """Batch 5 review: a second hangup (e.g. the unavailable line and a goodbye at once) does nothing."""
    log = []

    async def send_result():
        log.append("result")

    async def delete_room():
        log.append("delete")

    hooks = LiveKitHooks(FakeLKSession(log), agent=None, send_result=send_result, delete_room=delete_room)
    await asyncio.gather(hooks.hangup(), hooks.hangup())
    await hooks.hangup()
    assert log.count("result") == 1 and log.count("delete") == 1


class _ClosingSession(rtc.EventEmitter):
    """An AgentSession that refuses generate_reply as a closing one does (agent_session.py)."""

    def __init__(self, message="AgentSession is closing, cannot use generate_reply()"):
        super().__init__()
        self.message = message

    def generate_reply(self):
        raise RuntimeError(self.message)


class _Agent:
    def __init__(self):
        from livekit.agents.llm import ChatContext
        self.chat_ctx = ChatContext.empty()

    async def update_chat_ctx(self, ctx):
        self.chat_ctx = ctx


async def test_the_opening_is_skipped_quietly_when_the_caller_has_left(tmp_path):
    """Live log 2026-12-14 07:25:44: the opening timer fired while the session was closing ("Task exception was never
    retrieved ... AgentSession is closing")."""
    from order_agent.controller.job import Opening

    job = FakeJob()
    job.opening = Opening(0.0, "Open the call.")
    call_session = CallSession(job, reports_dir=tmp_path, now=NOW)
    call_session.attach_hooks(LiveKitHooks(_ClosingSession(), _Agent()))
    failed = []
    asyncio.get_running_loop().set_exception_handler(lambda _loop, context: failed.append(context))
    call_session.channel_opened()
    task = call_session._opening._task
    await asyncio.wait({task})
    assert task.exception() is None and failed == []


async def test_inject_still_raises_other_errors():
    import pytest

    with pytest.raises(RuntimeError, match="no activity"):
        await LiveKitHooks(_ClosingSession("no activity"), _Agent()).inject("Open the call.")
