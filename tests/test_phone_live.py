"""The live phone line (spec 012 T008): what it does with the LiveKit room, with a fake room and session."""

import asyncio
from types import SimpleNamespace

import pytest
from livekit import rtc

from livekit_fakes import NOW, FakeJob, settle, written_reports
from order_agent.config import Settings
from order_agent.controller.session import CallSession
from order_agent.heads.livekit.phone import live
from order_agent.heads.livekit.phone.live import PhoneLine


class FakeRoom(rtc.EventEmitter):
    def __init__(self, *identities) -> None:
        super().__init__()
        self.remote_participants = {i: SimpleNamespace(identity=i) for i in identities}
        self.local_participant = None
        self.name = "call-c-1"

    def hang_up(self, identity="phone") -> None:
        gone = self.remote_participants.pop(identity)
        self.emit("participant_disconnected", gone)


class FakeCtx:
    def __init__(self, room) -> None:
        self.room, self.shutdowns, self.deleted = room, [], 0

    def shutdown(self, reason=""):
        self.shutdowns.append(reason)

    async def delete_room(self):
        self.deleted += 1

    async def wait_for_participant(self, *, identity, kind):
        if identity not in self.room.remote_participants:
            await asyncio.Event().wait()
        return self.room.remote_participants[identity]


class FakeSession(rtc.EventEmitter):
    def __init__(self) -> None:
        super().__init__()
        self.log = []
        self.stt = None

    async def start(self, agent, *, room, room_options):
        self.log.append(("start", room_options.participant_identity, room_options.close_on_disconnect,
                         list(room_options.participant_kinds)))


@pytest.fixture
def rig(tmp_path, monkeypatch):
    written_reports(monkeypatch)
    room = FakeRoom("phone")
    ctx = FakeCtx(room)
    session = FakeSession()
    opened = []
    hooks = SimpleNamespace(hangup=None)

    def wire(_ctx, _call, _settings, _parts, **options):
        return SimpleNamespace(session=session, agent="agent", hooks=hooks, options=options,
                               bridge=SimpleNamespace(channel_up=lambda: opened.append(True)))

    monkeypatch.setattr(live, "wire", wire)
    call = CallSession(FakeJob(), reports_dir=tmp_path, now=NOW)
    freed = []

    async def free_room(_settings, name):
        freed.append(name)

    line = PhoneLine(ctx, Settings(), parts=None, free_room=free_room)
    return SimpleNamespace(room=room, ctx=ctx, session=session, opened=opened, call=call, line=line, hooks=hooks, freed=freed)


async def _note(*_args, **_kwargs):
    pass


async def test_the_session_listens_to_the_phone_not_to_the_page(rig):
    await rig.line.talk(rig.call, _note)
    assert rig.session.log == [("start", "phone", True, [rtc.ParticipantKind.PARTICIPANT_KIND_SIP])]
    assert rig.opened == [True]  # the opening timer starts now, not earlier


async def test_the_phone_hanging_up_ends_the_job_whatever_the_reason(rig):
    await rig.line.talk(rig.call, _note)
    rig.room.emit("participant_disconnected", SimpleNamespace(identity="someone"))
    assert rig.ctx.shutdowns == []
    rig.room.hang_up()
    assert rig.ctx.shutdowns == ["the phone hung up"]


async def test_hanging_up_at_the_moment_of_answering_ends_the_job(rig, monkeypatch):
    monkeypatch.setattr(live, "PHONE_JOIN_SECS", 0.01)
    rig.room.remote_participants.clear()
    await rig.line.talk(rig.call, _note)
    assert rig.ctx.shutdowns == ["the phone hung up"] and rig.opened == [] and rig.session.log == []


async def test_hanging_up_while_the_session_starts_ends_the_job(rig):
    async def start(agent, *, room, room_options):
        rig.room.hang_up()

    rig.session.start = start
    await rig.line.talk(rig.call, _note)
    assert rig.ctx.shutdowns == ["the phone hung up"] and rig.opened == []


async def test_ringing_and_a_vanished_room_are_reported(rig):
    seen = []
    rig.line.watch(ringing=lambda: seen.append("ringing"), gone=lambda: seen.append("gone"))
    phone = SimpleNamespace(identity="phone", attributes={"sip.callStatus": "dialing"})
    rig.room.emit("participant_attributes_changed", {"sip.callStatus": "dialing"}, phone)
    assert seen == []
    phone.attributes["sip.callStatus"] = "ringing"
    rig.room.emit("participant_attributes_changed", {"sip.callStatus": "ringing"}, phone)
    rig.room.emit("participant_connected", phone)  # it may join when it already rings
    other = SimpleNamespace(identity="x", attributes={"sip.callStatus": "ringing"})
    rig.room.emit("participant_attributes_changed", {"sip.callStatus": "ringing"}, other)
    assert seen == ["ringing", "ringing"]
    rig.room.emit("disconnected", "ROOM_DELETED")
    assert seen[-1] == "gone"


async def test_a_dial_request_that_outlives_a_cancel_is_hung_up_as_well(rig, monkeypatch):
    """Review I2: the request was on its way when the room was deleted, and may open it again with a phone in it."""
    answer = asyncio.Event()

    async def dial(_settings, _phone, _room):
        await answer.wait()

    monkeypatch.setattr(live.dialer, "dial", dial)
    dialling = asyncio.ensure_future(rig.line.dial("phone"))
    await settle()
    dialling.cancel()
    releasing = asyncio.ensure_future(rig.line.release())
    await settle()
    assert rig.freed == ["call-c-1"] and not releasing.done()
    answer.set()
    await releasing
    assert rig.freed == ["call-c-1"] * 2


async def test_a_dial_request_that_never_returns_is_given_up(rig, monkeypatch):
    async def dial(*_args):
        await asyncio.Event().wait()

    monkeypatch.setattr(live.dialer, "dial", dial)
    monkeypatch.setattr(live, "REQUEST_END_SECS", 0.01)
    dialling = asyncio.ensure_future(rig.line.dial("phone"))
    await settle()
    dialling.cancel()
    await rig.line.release()
    assert len(rig.freed) == 2


async def test_release_without_a_pending_request_deletes_the_room_once(rig):
    await rig.line.release()
    assert rig.freed == ["call-c-1"]


async def test_the_goodbye_is_not_cut_off_by_the_hang_up(rig, monkeypatch):
    """The room is deleted a moment after the last words were sent: they are still on their way to the phone."""
    slept = []

    async def sleep(secs):
        slept.append(secs)

    line = PhoneLine(rig.ctx, Settings(), parts=None, sleep=sleep)
    await line.hang_up_phone()
    assert slept == [live.LAST_WORDS_SECS] and rig.ctx.deleted == 1
    await settle()
