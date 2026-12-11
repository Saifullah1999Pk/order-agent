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
