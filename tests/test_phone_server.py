"""The agent server's phone calls (spec 012 T008): dial first, talk only once answered (FR-003), no conversation and no
report when nobody answers. Fakes only: nothing is dialled."""

import asyncio
import json

import pytest
from livekit import api
from loguru import logger

from livekit_web_fakes import FakeClock, settle
from order_agent.config import Settings
from order_agent.heads.livekit.server import CallServer, read_phone_id
from order_agent.jobs.registry import JobRegistry
from order_agent.jobs.restaurant_order.job import RestaurantOrderJob
from test_livekit_server import NOW, RESTAURANTS, FakeCallbacks, FakeCtx, FakeRequest, _metadata

BUSY = api.SipCallError("unavailable", "", status=503, metadata={"sip_status_code": "486"})
PHONES = 'phones:\n  - {id: robot, name: Test restaurant, to: "sip:robot@203.0.113.5:5070", purpose: restaurant}\n'


class FakeLine:
    """Stands in for phone/live.py's PhoneLine: outcomes as in test_phone_dialer."""

    handed_over = False

    def __init__(self, log, *outcomes) -> None:
        self.log, self.outcomes = log, list(outcomes)
        self.talk_error = None

    def watch(self, *, ringing, gone):
        self.ringing, self.gone = ringing, gone

    async def dial(self, phone):
        self.log.append(("dial", phone.id))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, asyncio.Event):
            await outcome.wait()
        elif outcome is not None:
            raise outcome

    async def release(self):
        self.log.append(("release",))

    async def talk(self, call, note):
        self.log.append(("talk", call))
        self.note = note
        if self.talk_error is not None:
            raise self.talk_error


class PhoneCallbacks(FakeCallbacks):
    check_ins, alive_status = 0, 200

    async def phone_status(self, call_id, room, status, *, attempt=0, result="", detail=""):
        assert (call_id, room) == ("c-1", "call-c-1")
        if status == "alive":
            self.check_ins += 1
            return self.alive_status
        self.log.append(("status", status, attempt, result, detail))
        return 200


class Rig:
    def __init__(self, tmp_path, *outcomes, phones=PHONES) -> None:
        (tmp_path / "phones.yaml").write_text(phones, encoding="utf-8")
        self.callbacks = PhoneCallbacks()
        self.log = self.callbacks.log
        self.line = FakeLine(self.log, *outcomes)
        self.clock = FakeClock()
        self.open_error = None

        async def open_line(ctx, settings):
            self.log.append(("open",))
            if self.open_error is not None:
                raise self.open_error
            return self.line

        async def free_room(_settings, room):
            self.log.append(("free_room", room))

        async def no_browser_session(*_args):
            raise AssertionError("a phone call must not start the browser session")

        self.settings = Settings(reports_dir=tmp_path / "reports", phones_path=tmp_path / "phones.yaml")
        self.server = CallServer(self.settings, registry=JobRegistry(RESTAURANTS), callbacks=self.callbacks,
                                 start_session=no_browser_session, open_line=open_line, free_room=free_room, clock=lambda: NOW,
                                 sleep=self.clock.sleep)
        self.ctx = FakeCtx(_metadata(phone_id="robot"))

    def steps(self) -> list[str]:
        return [e[1] if e[0] == "status" else e[0] for e in self.log]


def test_the_phone_id_comes_from_the_dispatch():
    assert read_phone_id(_metadata(phone_id="robot")) == "robot"
    assert read_phone_id(_metadata()) is None


async def test_the_conversation_starts_only_when_the_phone_is_answered(tmp_path):
    answered = asyncio.Event()
    rig = Rig(tmp_path, answered)
    entry = asyncio.ensure_future(rig.server.entrypoint(rig.ctx))
    await settle()
    assert rig.steps() == ["open", "dialling", "dial"]
    rig.line.ringing()
    await settle()
    assert rig.steps()[-1] == "ringing"
    answered.set()
    await entry
    assert rig.steps()[-2:] == ["answered", "talk"]
    call = rig.log[-1][1]
    assert isinstance(call.job, RestaurantOrderJob)  # FR-001: the same job, rules and report as the browser call
    assert rig.ctx.shutdowns == []
    await rig.ctx.run_shutdown()
    end = rig.log[-1]
    assert end[:4] == ("call_end", "c-1", "call-c-1", "call_dropped") and end[4].endswith(".json")


async def test_nobody_answers_no_session_and_no_conversation_report(tmp_path):
    rig = Rig(tmp_path, BUSY, BUSY, BUSY)
    entry = asyncio.ensure_future(rig.server.entrypoint(rig.ctx))
    await rig.clock.advance(60)
    await entry
    assert "talk" not in rig.steps() and rig.steps().count("dial") == 3
    assert rig.log[-1] == ("status", "finished", 3, "busy", "sip 486")
    assert rig.ctx.shutdowns
    await rig.ctx.run_shutdown()
    assert rig.log[-2:] == [("release",), ("call_end", "c-1", "call-c-1", "no_report", "")]  # the line first
    assert not (tmp_path / "reports").exists()


async def test_busy_once_then_the_order_goes_ahead(tmp_path):
    rig = Rig(tmp_path, BUSY, None)
    entry = asyncio.ensure_future(rig.server.entrypoint(rig.ctx))
    await rig.clock.advance(30)
    await entry
    assert rig.steps()[-1] == "talk"


async def test_the_room_going_away_stops_the_dialling(tmp_path):
    """The tester's Cancel deletes the room: the phone stops ringing and is not dialled again."""
    rig = Rig(tmp_path, asyncio.Event())
    entry = asyncio.ensure_future(rig.server.entrypoint(rig.ctx))
    await settle()
    rig.line.gone()
    await entry
    assert "talk" not in rig.steps() and rig.ctx.shutdowns
    assert not any(e[0] == "status" and e[1] == "finished" for e in rig.log)


@pytest.mark.parametrize("case", ["models fail", "phone not saved any more", "file broken"])
async def test_a_fault_before_dialling_is_posted_and_ends_the_job(tmp_path, case):
    phones = {"phone not saved any more": PHONES.replace("robot,", "other,"), "file broken": "phones: 1"}.get(case, PHONES)
    rig = Rig(tmp_path, None, phones=phones)
    if case == "models fail":
        rig.open_error = RuntimeError("no model")
    await rig.server.entrypoint(rig.ctx)
    assert "dial" not in rig.steps()
    assert rig.log[-1][:4] == ("status", "finished", 0, "fault") and rig.ctx.shutdowns
    await rig.ctx.run_shutdown()
    assert rig.log[-2] == ("free_room", "call-c-1") and rig.log[-1][0] == "call_end"


async def test_a_conversation_that_cannot_start_hangs_up_as_a_fault(tmp_path):
    rig = Rig(tmp_path, None)
    rig.line.talk_error = RuntimeError("no session")
    await rig.server.entrypoint(rig.ctx)
    assert rig.log[-1] == ("status", "finished", 1, "answered", "fault") and rig.ctx.shutdowns
    await rig.ctx.run_shutdown()
    assert rig.log[-1][3] == "call_dropped"  # the phone was answered: there is a report


async def test_the_agent_checks_in_from_start_to_end(tmp_path):
    """Reviews I1 and M6: the web app takes an agent it has not heard from for 20 s for dead."""
    rig = Rig(tmp_path, None)
    await rig.server.entrypoint(rig.ctx)
    before = rig.callbacks.check_ins
    assert before >= 1
    await rig.clock.advance(30)
    assert rig.callbacks.check_ins >= before + 5 and rig.ctx.shutdowns == []
    rig.callbacks.alive_status = None  # the web app restarts: the conversation goes on
    await rig.clock.advance(30)
    assert rig.ctx.shutdowns == []
    await rig.ctx.run_shutdown()
    count = rig.callbacks.check_ins
    await rig.clock.advance(30)
    assert rig.callbacks.check_ins == count


async def test_a_call_the_web_app_does_not_know_any_more_hangs_up(tmp_path):
    rig = Rig(tmp_path, None)
    await rig.server.entrypoint(rig.ctx)
    rig.callbacks.alive_status = 409
    await rig.clock.advance(10)
    assert len(rig.ctx.shutdowns) == 1
    await rig.ctx.run_shutdown()
    assert ("release",) in rig.log


async def test_a_refused_check_in_also_stops_the_dialling(tmp_path):
    rig = Rig(tmp_path, asyncio.Event())
    entry = asyncio.ensure_future(rig.server.entrypoint(rig.ctx))
    await settle()
    rig.callbacks.alive_status = 409
    await rig.clock.advance(10)
    await entry
    assert "talk" not in rig.steps() and rig.ctx.shutdowns


@pytest.mark.parametrize("where", ["open", "talk"])
async def test_no_address_reaches_the_log_not_even_in_a_traceback(tmp_path, where):
    """Review M3: loguru shows the values of local variables in its tracebacks."""
    rig = Rig(tmp_path, None)

    async def broken(*_args):
        request = {"hostname": "203.0.113.5:5070", "user": "robot"}
        raise RuntimeError(f"cannot dial {request}")

    if where == "open":
        rig.server._open_line = broken
    else:
        rig.line.talk = broken
    lines = []
    sink = logger.add(lines.append, level=0, diagnose=True, backtrace=True)
    try:
        await rig.server.entrypoint(rig.ctx)
    finally:
        logger.remove(sink)
    text = "".join(lines)
    assert "RuntimeError" in text and "test_phone_server.py" in text  # what and where, still
    assert "203.0.113.5" not in text


async def test_the_talk_can_say_what_the_call_turned_out_to_be(tmp_path):
    rig = Rig(tmp_path, BUSY, None)
    entry = asyncio.ensure_future(rig.server.entrypoint(rig.ctx))
    await rig.clock.advance(30)
    await entry
    await rig.line.note("voicemail")
    assert rig.log[-1] == ("status", "finished", 2, "voicemail", "")


async def test_a_phone_job_is_accepted_like_any_other(tmp_path):
    rig = Rig(tmp_path)
    await rig.server.on_request(FakeRequest(_metadata(phone_id="robot"), log=rig.log))
    assert [e[0] for e in rig.log] == ["call_start", "accept"]
