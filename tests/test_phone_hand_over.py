"""Handing a caller over on the live line (spec 012 T026): staff ring into the same room, a person is told who waits, and the
agent leaves without taking the line down. Fake room, session and LiveKit: nothing is dialled."""

import asyncio
from types import SimpleNamespace

import pytest
from livekit import api

from livekit_fakes import settle
from order_agent.config import Settings
from order_agent.controller.job import HandOver
from order_agent.heads.livekit.phone import live
from order_agent.heads.livekit.phone.dialer import dial_request
from order_agent.heads.livekit.phone.live import PhoneLine
from order_agent.heads.livekit.phone.phones import SavedPhone
from test_phone_live import CUSTOMER, incoming, rig  # noqa: F401 (fixtures)

STAFF = SavedPhone("desk", "Front desk", "staff", "sip", "desk", "203.0.113.6:5060")
WORDS = HandOver("One moment please.", "Hello, a customer is on the line.")
BUSY = api.SipCallError("unavailable", "", status=503, metadata={"sip_status_code": "486"})


def test_staff_ring_for_a_shorter_time_under_a_name_of_their_own():
    request = dial_request(Settings(), STAFF, "room", identity="staff", ring_secs=25)
    assert (request.participant_identity, request.ringing_timeout.seconds) == ("staff", 25)
    assert request.hide_phone_number and request.wait_until_answered


class Handle:
    async def wait_for_playout(self):
        await asyncio.sleep(0)


@pytest.fixture
async def desk(incoming, monkeypatch):  # noqa: F811
    """An answered call whose staff phone does what the test says."""
    r = incoming
    r.log, r.verdict, r.statuses, r.machine = [], "answered", {}, False
    r.outcome = None  # of the dialling: None answered, an exception, or an event to wait for

    def say(text, **options):
        r.log.append(("say", text, options.get("allow_interruptions")))
        return Handle()

    async def post(status, *, attempt=0, result="", detail=""):
        r.log.append((status, attempt, result, detail))
        answers = r.statuses.get(status, [200])
        return answers.pop(0) if len(answers) > 1 else answers[0]

    async def dial(_settings, phone, room, *, identity, ring_secs):
        r.log.append(("dial", phone.id, room, identity, ring_secs))
        if isinstance(r.outcome, asyncio.Event):
            await r.outcome.wait()
        elif r.outcome is not None:
            raise r.outcome
        r.room.remote_participants["staff"] = SimpleNamespace(identity="staff", attributes={})

    async def verdict():
        return r.verdict

    async def stop():
        r.log.append(("deaf",))

    async def make_sound(_parts, text):
        return [text]

    async def hang_up(_settings, room, identity):
        r.log.append(("hang up", identity))
        if identity in r.room.remote_participants:
            r.room.hang_up(identity)

    async def free_room(_settings, name):
        r.log.append(("free_room", name))

    async def nap(_secs):
        await asyncio.sleep(0)

    r.session.say, r.listening = say, []
    r.session.input = SimpleNamespace(set_audio_enabled=r.listening.append)
    monkeypatch.setattr(live.dialer, "dial", dial)
    monkeypatch.setattr(live, "make_sound", make_sound)
    monkeypatch.setattr(live, "listen_to", lambda _participant, _parts: SimpleNamespace(
        verdict=verdict, stop=stop, machine=r.machine))
    r.line = PhoneLine(r.ctx, Settings(), parts=None, sleep=nap, free_room=free_room, hang_up=hang_up)
    r.pick_up()
    await r.line.answer(r.call, _note, CUSTOMER, lambda: None)
    r.hand_over = lambda: r.line.hand_over(STAFF, WORDS, post)
    return r


async def _note(*_args, **_kwargs):
    pass


def _kinds(log) -> list[str]:
    return [entry[0] for entry in log]


async def test_connected_the_agent_introduces_the_caller_and_leaves_the_line_up(desk):
    assert await desk.hand_over() is True
    assert _kinds(desk.log) == ["say", "staff_dialling", "dial", "say", "handed_over", "deaf"]
    assert desk.log[0][1] == WORDS.wait and desk.log[3] == ("say", WORDS.introduction, False)
    assert desk.log[1] == ("staff_dialling", 1, "", "desk")
    assert desk.log[2] == ("dial", "desk", "call-c-1", "staff", 25)
    assert desk.options["away"]()  # from now on the agent answers nobody
    await desk.line.hang_up_phone()  # the session's end
    await desk.line.release()  # the job's end
    assert "free_room" not in _kinds(desk.log) and desk.ctx.deleted == 0
    assert [(line.role, line.text) for line in desk.call.transcript] == [
        ("agent", WORDS.wait), ("agent", WORDS.introduction)]


@pytest.mark.parametrize("outcome, verdict, result, detail", [
    (BUSY, "", "busy", "sip 486"), (None, "no_answer", "no_answer", "silent"), (None, "voicemail", "voicemail", "")])
async def test_not_connected_the_caller_stays_with_the_agent(desk, outcome, verdict, result, detail):
    desk.outcome, desk.verdict = outcome, verdict
    assert await desk.hand_over() is False
    assert ("staff_finished", 1, result, detail) in desk.log
    assert ("hang up", "staff") in desk.log  # that leg only, and always: LiveKit may still be ringing it
    assert WORDS.introduction not in [entry[1] for entry in desk.log if entry[0] == "say"]
    assert desk.ctx.shutdowns == [] and not desk.options["away"]()
    desk.outcome, desk.verdict = None, "answered"
    assert await desk.hand_over() is True  # and it can be tried again
    assert ("staff_dialling", 2, "", "desk") in desk.log
    await desk.line.release()
    assert "free_room" not in _kinds(desk.log)


async def test_the_agent_hears_nothing_while_staff_ring(desk):
    """Review I2: from "One moment please" to the end of the handover, or until nobody was free."""
    desk.outcome, desk.verdict = asyncio.Event(), "no_answer"
    trying = asyncio.ensure_future(desk.hand_over())
    await settle()
    assert desk.options["away"]() and desk.listening == [False]
    desk.outcome.set()
    assert await trying is False
    assert not desk.options["away"]() and desk.listening == [False, True]
    desk.verdict = "answered"
    assert await desk.hand_over() is True
    assert desk.options["away"]() and desk.listening == [False, True, False]


async def test_the_caller_hanging_up_stops_the_staff_phone_at_once(desk):
    desk.outcome = asyncio.Event()
    trying = asyncio.ensure_future(desk.hand_over())
    await settle()
    desk.room.hang_up(CUSTOMER)
    await settle()
    assert desk.ctx.shutdowns == ["the phone hung up"]
    assert ("free_room", "call-c-1") in desk.log  # not only when the job has ended
    desk.outcome.set()
    assert await trying is False
    assert "handed_over" not in _kinds(desk.log)


@pytest.mark.parametrize("moment", ["the line", "the post"])
async def test_a_caller_who_leaves_before_the_dialling_rings_nobody(desk, moment):
    """Review I1: "One moment please" takes two seconds, in which some callers change their minds."""
    waiting = asyncio.Event()
    say = desk.session.say

    class Slow:
        async def wait_for_playout(self):
            await waiting.wait()

    def slow_say(text, **options):
        say(text, **options)
        return Slow()

    async def slow_post(status, **values):
        desk.log.append((status, values))
        await waiting.wait()
        return 200

    if moment == "the line":
        desk.session.say = slow_say
        trying = asyncio.ensure_future(desk.hand_over())
    else:
        trying = asyncio.ensure_future(desk.line.hand_over(STAFF, WORDS, slow_post))
    await settle()
    desk.room.hang_up(CUSTOMER)
    waiting.set()
    assert await asyncio.wait_for(trying, 1) is False
    await settle()
    assert "dial" not in _kinds(desk.log)


async def test_a_caller_who_left_at_the_very_last_moment(desk):
    async def post(status, **_values):
        if status == "staff_dialling":
            desk.room.hang_up(CUSTOMER)  # and the answer is there already
        desk.log.append((status,))
        return 200

    assert await desk.line.hand_over(STAFF, WORDS, post) is False
    assert "dial" not in _kinds(desk.log)


async def test_the_attempt_of_a_caller_who_left_is_cancelled(desk):
    """Review M5: not a fault of LiveKit's, which is what the deleted room looks like."""
    desk.outcome = asyncio.Event()
    trying = asyncio.ensure_future(desk.hand_over())
    await settle()
    desk.room.hang_up(CUSTOMER)
    assert await asyncio.wait_for(trying, 1) is False
    assert ("staff_finished", 1, "no_answer", "cancelled") in desk.log


@pytest.mark.parametrize("broken", ["listening", "verdict", "introduction", "post"])
async def test_whatever_fails_after_the_dialling_hangs_the_staff_up(desk, monkeypatch, broken):
    """Review I3: the customer would be left with a stranger and an agent that says nothing."""
    say = desk.session.say

    async def fails(*_args, **_values):
        raise RuntimeError("broken")

    async def verdict():
        return "answered"

    def no_ear(*_args):
        raise RuntimeError("broken")

    def say_once(text, **options):
        if text == WORDS.introduction:
            raise RuntimeError("the session is closing")
        return say(text, **options)

    post_error = {"handed_over"} if broken == "post" else set()

    async def post(status, *, attempt=0, result="", detail=""):
        desk.log.append((status, attempt, result, detail))
        if status in post_error:
            raise RuntimeError("broken")
        return 200

    if broken == "listening":
        monkeypatch.setattr(live, "listen_to", no_ear)
    elif broken == "verdict":
        monkeypatch.setattr(live, "listen_to", lambda *_a: SimpleNamespace(verdict=fails, stop=fails, machine=False))
    elif broken == "introduction":
        desk.session.say = say_once
    assert await desk.line.hand_over(STAFF, WORDS, post) is False
    assert ("hang up", "staff") in desk.log and ("staff_finished", 1, "fault", "RuntimeError") in desk.log
    assert not desk.options["away"]()


async def test_a_staff_phone_that_comes_late_is_hung_up(desk):
    """Our request to LiveKit broke off, but it went on ringing."""
    desk.outcome = OSError("connection lost")
    assert await desk.hand_over() is False
    desk.log.clear()
    desk.room.emit("participant_connected", SimpleNamespace(identity="staff", attributes={}))
    await settle()
    assert desk.log == [("hang up", "staff")]


async def test_staff_who_leave_during_the_introduction(desk):
    say = desk.session.say

    def leaves(text, **options):
        if text == WORDS.introduction:
            desk.room.hang_up("staff")
        return say(text, **options)

    desk.session.say = leaves
    assert await desk.hand_over() is False
    assert ("staff_finished", 1, "no_answer", "left") in desk.log and "handed_over" not in _kinds(desk.log)


async def test_a_machine_noticed_during_the_introduction(desk, monkeypatch):
    async def verdict():
        return "answered"

    async def stop():
        pass

    monkeypatch.setattr(live, "listen_to", lambda *_args: SimpleNamespace(verdict=verdict, stop=stop, machine=True))
    assert await desk.hand_over() is False
    assert ("staff_finished", 1, "voicemail", "") in desk.log and ("hang up", "staff") in desk.log


async def test_nothing_is_dialled_without_the_web_apps_word(desk):
    for answer in (None, 409):
        desk.log.clear()
        desk.statuses["staff_dialling"] = [answer]
        assert await desk.hand_over() is False
        assert "dial" not in _kinds(desk.log)
        # no answer: the web app may have noted the attempt all the same; a refusal notes none
        assert ("staff_finished" in _kinds(desk.log)) is (answer is None)


async def test_the_agent_stays_until_the_web_app_has_taken_the_call(desk):
    """Otherwise nobody would end it."""
    desk.statuses["handed_over"] = [None, None, 200]
    assert await desk.hand_over() is True
    assert _kinds(desk.log).count("handed_over") == 3


@pytest.mark.parametrize("who", [CUSTOMER, "staff"])
async def test_somebody_leaves_before_the_web_app_answers(desk, who):
    desk.statuses["handed_over"] = [None]
    trying = asyncio.ensure_future(desk.hand_over())
    await settle(50)
    assert not trying.done()
    desk.room.hang_up(who)
    await settle(50)
    assert trying.done() and not trying.result()
    assert bool(desk.ctx.shutdowns) is (who == CUSTOMER)


async def test_the_silence_limit_waits_meanwhile(desk):
    watch = desk.line._watch
    assert watch._silence.pending
    desk.outcome = asyncio.Event()
    trying = asyncio.ensure_future(desk.hand_over())
    await settle()
    assert not watch._silence.pending
    trying_again = desk.outcome
    desk.verdict = "no_answer"
    trying_again.set()
    await trying
    assert watch._silence.pending


async def test_an_introduction_whose_sound_cannot_be_made_beforehand_is_still_said(desk, monkeypatch):
    async def fails(_parts, _text):
        raise RuntimeError("no voice")

    monkeypatch.setattr(live, "make_sound", fails)
    assert await desk.hand_over() is True
    assert ("say", WORDS.introduction, False) in desk.log
