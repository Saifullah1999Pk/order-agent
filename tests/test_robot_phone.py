"""The robot phone (spec 012 T012, FR-013): its messages, its sound, and whole calls from a test caller on 127.0.0.1."""

import asyncio
import json
import wave

import numpy as np
import pytest

from order_agent.evaltools.robot_phone import sip
from order_agent.evaltools.robot_phone.audio import FarEnd, beep, from_ulaw, read_wav, to_8k, to_ulaw
from order_agent.evaltools.robot_phone.phone import RobotPhone, Timing
from order_agent.evaltools.robot_phone.scripts import CASES, all_lines, case_of, voice_file
from sip_caller import SipCaller

FAST = Timing(ring=0.05, turn_gap=0.2, min_turn=0.1, before_greeting=0.02, repeat_after=5.0, longest_call=10.0,
              resend=0.05)


# --- sound


def test_ulaw_is_the_g711_table():
    """Known values of the standard, and back within its precision."""
    assert list(to_ulaw(np.array([0, -1, 32767, -32768, 1000, -1000], np.int16))) == [0xFF, 0x7F, 0x80, 0x00, 0xCE, 0x4E]
    samples = np.arange(-32000, 32000, 37, dtype=np.int16)
    back = from_ulaw(to_ulaw(samples)).astype(np.int32)
    assert np.all(np.abs(back - samples) <= np.abs(samples.astype(np.int32)) * 0.04 + 8)


def test_resampling_keeps_the_tone_and_the_length():
    secs = np.arange(24000) / 24000
    out = to_8k((10000 * np.sin(2 * np.pi * 440 * secs)).astype(np.int16), 24000)
    assert len(out) == 8000
    assert np.argmax(np.abs(np.fft.rfft(out))) == 440 and 9000 < np.max(out) < 11000
    assert len(beep()) == 8000 // 2


def test_the_far_end_has_finished_after_enough_speech_and_a_gap():
    far = FarEnd(min_turn=0.8, turn_gap=1.5)
    loud, quiet = np.full(160, 3000, np.int16), np.zeros(160, np.int16)
    now = 0.0

    def play(frame, secs):
        nonlocal now
        for _ in range(round(secs / 0.02)):
            now += 0.02
            far.heard(frame, now)

    play(loud, 0.4)  # "Okay." is not a turn
    play(quiet, 2.0)
    assert not far.finished(now)
    play(loud, 0.6)
    play(quiet, 1.0)  # a pause between two sentences
    play(loud, 0.6)
    assert not far.finished(now)
    now += 1.6  # no packets at all is silence too
    assert far.finished(now) and far.voiced_secs == pytest.approx(1.6)
    far.reset()
    assert not far.finished(now)


# --- messages


INVITE = ("INVITE sip:robot-busy@203.0.113.5:5070 SIP/2.0\r\nv: SIP/2.0/UDP 203.0.113.7;branch=a\r\n"
          "Via: SIP/2.0/UDP 10.0.0.1;branch=b\r\nRecord-Route: <sip:203.0.113.7;lr>, <sip:203.0.113.8:5061;lr>\r\n"
          "f: <sip:agent@x>;tag=1\r\nt: <sip:robot-busy@203.0.113.5>\r\ni: abc\r\nCSeq: 7 INVITE\r\n"
          "m: <sip:livekit@203.0.113.9:5060;transport=udp>\r\nl: 0\r\n\r\n").encode()


def test_parse_reads_short_header_names_and_repeated_headers():
    message = sip.parse(INVITE)
    assert (message.method, message.user, message.header("call-id"), message.cseq) == ("INVITE", "robot-busy", "abc", 7)
    assert len(message.headers("via")) == 2


@pytest.mark.parametrize("junk", [b"", b"\x00\xff\xfe", b"hello", b"INVITE\r\n\r\n", b"OPTIONS sip:x SIP/2.0\r\n\r\n"])
def test_junk_is_not_a_message(junk):
    assert sip.parse(junk) is None


def test_a_response_carries_what_the_caller_needs_back():
    text = sip.response(sip.parse(INVITE), 486, "Busy Here", tag="t9", contact="sip:robot@203.0.113.5:5070").decode()
    lines = text.split("\r\n")
    assert lines[0] == "SIP/2.0 486 Busy Here"
    assert [line for line in lines if line.startswith("Via")] == ["Via: SIP/2.0/UDP 203.0.113.7;branch=a",
                                                                   "Via: SIP/2.0/UDP 10.0.0.1;branch=b"]
    assert "To: <sip:robot-busy@203.0.113.5>;tag=t9" in lines and "CSeq: 7 INVITE" in lines
    assert sum(line.startswith("Record-Route") for line in lines) == 1 and "Content-Length: 0" in lines
    trying = sip.response(sip.parse(INVITE), 100, "Trying", tag="t9", contact="x").decode()
    assert "tag=t9" not in trying


def test_bye_goes_back_through_the_recorded_route():
    text = sip.bye(sip.parse(INVITE), tag="t9", via="203.0.113.5:5070").decode()
    lines = text.split("\r\n")
    assert lines[0] == "BYE sip:livekit@203.0.113.9:5060;transport=udp SIP/2.0"
    assert "Route: <sip:203.0.113.7;lr>, <sip:203.0.113.8:5061;lr>" in lines
    assert "From: <sip:robot-busy@203.0.113.5>;tag=t9" in lines and "To: <sip:agent@x>;tag=1" in lines
    assert sip.route_address(sip.parse(INVITE)) == ("203.0.113.7", 5060)


def test_sdp_answer_is_pcmu_at_the_public_address():
    offer = "v=0\r\nc=IN IP4 203.0.113.7\r\nm=audio 4000 RTP/AVP 9 0 8 101\r\na=rtpmap:101 telephone-event/8000\r\n"
    assert sip.media_address(offer) == ("203.0.113.7", 4000)
    assert sip.media_address(offer.replace(" 0 ", " ")) is None  # nothing the robot can speak
    assert sip.media_address("v=0\r\n") is None
    answer = sip.sdp_answer("203.0.113.5", 5080)
    assert "c=IN IP4 203.0.113.5" in answer and "m=audio 5080 RTP/AVP 0 101" in answer and "PCMU/8000" in answer


# --- scripts


def test_every_order_script_has_one_possible_order():
    """Research R7: one dish whose second portion is over the 3000 budget, so the total is known before the call."""
    orders = [c for c in CASES.values() if c.total]
    assert len({c.script for c in orders}) >= 2
    for case in orders:
        assert case.dish_price + case.fees == case.total <= 3000 < 2 * case.dish_price + case.fees


def test_the_case_is_in_the_user_name():
    assert case_of("robot-busy", "robot") is CASES["busy"]
    assert case_of("robot", "robot") is None and case_of("100", "robot") is None
    assert case_of("robot-nonsense", "robot") is None and case_of("xrobot-busy", "robot") is None
    assert {"order-karahi", "order-mutton", "busy", "declined", "no-answer", "busy-once", "voicemail", "hang-up", "staff", "staff-busy",
            "staff-no-answer", "staff-silent"} == set(CASES)


# --- whole calls


@pytest.fixture
def voices(tmp_path):
    """Every scripted line as 0.3 s of tone, so a test call is quick."""
    folder = tmp_path / "voices"
    folder.mkdir()
    tone = (9000 * np.sin(np.arange(7200) / 5)).astype(np.int16)
    for line in all_lines():
        with wave.open(str(voice_file(folder, line)), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(24000)
            out.writeframes(tone.tobytes())
    return folder


@pytest.fixture
async def robot(tmp_path, voices):
    phone = RobotPhone(public_ip="127.0.0.1", port=0, media_port=0, user="robot", voices=voices,
                       log=tmp_path / "robot.jsonl", timing=FAST, bind="127.0.0.1")
    await phone.start()
    yield phone
    await phone.stop()


def _log(robot) -> list[dict]:
    return [json.loads(line) for line in robot.log_path.read_text(encoding="utf-8").splitlines()]


async def _logged(robot, count: int = 1) -> list[dict]:
    async with asyncio.timeout(5):
        while not robot.log_path.exists() or len(_log(robot)) < count:
            await asyncio.sleep(0.02)
    return _log(robot)


async def test_answers_greets_and_speaks_only_after_the_far_end(robot):
    async with SipCaller(robot.port) as caller:
        caller.invite()
        assert await caller.final() == 200
        assert caller.codes()[:2] == [100, 180]
        assert "PCMU" in caller.responses[-1] and "G722" not in caller.responses[-1]
        await caller.until(lambda: caller.loud_secs() > 0.2)  # the greeting
        await asyncio.sleep(0.6)
        greeting = caller.loud_secs()
        assert greeting < 0.35  # then it waits
        await caller.speak(0.3)
        assert caller.loud_secs() == greeting  # not while the far end speaks
        await caller.until(lambda: caller.loud_secs() > greeting + 0.2)
        caller.send("BYE")
        (entry,) = await _logged(robot)
        assert caller.codes()[-1] == 200
    assert (entry["case"], entry["result"], entry["ended_by"], entry["turns_heard"]) == (
        "order-karahi", "answered", "far_end", 1)
    assert len(entry["lines_said"]) == 2 and entry["heard_secs"] >= 0.28 and entry["talk_secs"] > 0.5


async def test_sound_is_paced_and_numbered_in_order(robot):
    async with SipCaller(robot.port) as caller:
        caller.invite()
        await caller.final()
        await asyncio.sleep(1.0)
        packets = list(caller.packets)
        caller.send("BYE")
        await _logged(robot)
    assert 40 <= len(packets) <= 60  # 50 a second
    assert all(len(p) == 172 and p[1] & 0x7F == 0 for p in packets)
    numbers = [int.from_bytes(p[2:4], "big") for p in packets]
    assert numbers == list(range(numbers[0], numbers[0] + len(numbers)))


async def test_the_last_line_is_repeated_for_every_further_turn(robot):
    async with SipCaller(robot.port) as caller:
        caller.invite()
        await caller.final()
        for _ in range(5):
            before = len(caller.heard)
            await asyncio.sleep(0.5)
            await caller.speak(0.2)
            await caller.until(lambda: np.any(np.abs(caller.heard[before + 4000:].astype(np.int32)) > 500))
        caller.send("BYE")
        (entry,) = await _logged(robot)
    script = CASES["order-karahi"].script
    assert entry["lines_said"][-1] == script.then and entry["lines_said"].count(script.then) >= 2


@pytest.mark.parametrize("case, code, result", [("busy", 486, "busy"), ("declined", 603, "declined")])
async def test_refusals(robot, case, code, result):
    async with SipCaller(robot.port, f"robot-{case}") as caller:
        caller.invite()
        assert await caller.final() == code
        (entry,) = await _logged(robot)
    assert (entry["case"], entry["result"], entry["talk_secs"]) == (case, result, 0)


async def test_never_answers_until_it_is_cancelled(robot):
    async with SipCaller(robot.port, "robot-no-answer") as caller:
        caller.invite()
        await caller.until(lambda: 180 in caller.codes())
        await asyncio.sleep(0.2)
        assert caller.codes() == [100, 180]
        caller.send("CANCEL", cseq=1)
        await caller.until(lambda: 487 in caller.codes())
        assert 200 in caller.codes()  # to the CANCEL itself
        (entry,) = await _logged(robot)
    assert entry["result"] == "cancelled"


async def test_cancelled_while_it_rings_before_the_answer(robot):
    robot.timing = Timing(**{**vars(FAST), "ring": 1.0})
    async with SipCaller(robot.port) as caller:
        caller.invite()
        await caller.until(lambda: 180 in caller.codes())
        caller.send("CANCEL", cseq=1)
        await caller.until(lambda: 487 in caller.codes())
        await asyncio.sleep(1.1)
        assert "INVITE" not in "".join(r for r in caller.responses if r.startswith("SIP/2.0 200"))


async def test_busy_once_then_answers(robot):
    async with SipCaller(robot.port, "robot-busy-once") as first:
        first.invite()
        assert await first.final() == 486
    async with SipCaller(robot.port, "robot-busy-once", call_id="call-2") as second:
        second.invite()
        assert await second.final() == 200
        second.send("BYE")
        entries = await _logged(robot, 2)
    assert [e["result"] for e in entries] == ["busy", "answered"]
    async with SipCaller(robot.port, "robot-busy-once", call_id="call-3") as third:
        third.invite()
        assert await third.final() == 486  # and the same again for the next test


async def test_voicemail_plays_its_greeting_and_listens(robot):
    async with SipCaller(robot.port, "robot-voicemail") as caller:
        caller.invite()
        await caller.final()
        await caller.until(lambda: caller.loud_secs() > 0.6)  # the greeting and the beep
        await asyncio.sleep(0.3)
        caller.send("BYE")
        (entry,) = await _logged(robot)
    assert entry["heard_secs"] == 0 and len(entry["lines_said"]) == 1


async def test_hangs_up_while_the_far_end_is_speaking(robot):
    async with SipCaller(robot.port, "robot-hang-up") as caller:
        caller.invite()
        await caller.final()
        await asyncio.sleep(0.5)
        await caller.speak(0.2)  # its first turn
        await asyncio.sleep(0.8)  # the robot answers
        speaking = asyncio.ensure_future(caller.speak(3.0))
        await caller.until(lambda: caller.requests)
        assert not speaking.done()
        speaking.cancel()
        assert caller.requests[0].startswith("BYE sip:livekit@127.0.0.1")
        (entry,) = await _logged(robot)
        await asyncio.sleep(0.3)
        assert len(caller.requests) == 1  # its 200 stopped the resending
    assert entry["ended_by"] == "robot"


async def test_hangs_up_when_the_far_end_says_too_little_to_count(robot):
    """Live calls 2026-12-16 17:14 and 17:18: "Take your time." was too short, and the robot never hung up."""
    robot.timing.hang_up_after = 0.5
    async with SipCaller(robot.port, "robot-hang-up") as caller:
        caller.invite()
        await caller.final()
        await asyncio.sleep(0.5)
        await caller.speak(0.2)  # its first turn; then nothing more
        await caller.until(lambda: caller.requests)
        (entry,) = await _logged(robot)
    assert entry["ended_by"] == "robot" and len(entry["lines_said"]) == 2


async def test_a_repeated_invite_gets_the_same_answer_and_no_second_call(robot):
    async with SipCaller(robot.port, ack=False) as caller:
        caller.invite()
        await caller.final()
        await caller.until(lambda: caller.codes().count(200) >= 2)  # resent until the ACK
        caller.invite()
        caller.send("ACK", cseq=1)
        await asyncio.sleep(0.2)
        count = caller.codes().count(200)
        await asyncio.sleep(0.3)
        assert caller.codes().count(200) == count
        assert len({r for r in caller.responses if r.startswith("SIP/2.0 200")}) == 1
        caller.send("BYE")
        assert len(await _logged(robot)) == 1


async def test_a_second_caller_hears_busy(robot):
    async with SipCaller(robot.port) as first, SipCaller(robot.port, call_id="call-2") as second:
        first.invite()
        await first.final()
        second.invite()
        assert await second.final() == 486
        first.send("BYE")
        entries = await _logged(robot, 2)
    assert [e["result"] for e in entries] == ["busy", "answered"]


@pytest.mark.parametrize("user", ["100", "robot", "admin", "robot-nonsense"])
async def test_strangers_get_no_answer_at_all(robot, user):
    async with SipCaller(robot.port, user) as caller:
        caller.invite()
        caller.send("OPTIONS")
        caller.send("BYE")
        caller.sip.sendto(b"\x00junk", caller.robot)
        await asyncio.sleep(0.2)
        assert caller.responses == []
    assert not robot.log_path.exists()


async def test_a_caller_without_pcmu_is_refused(robot):
    async with SipCaller(robot.port, codecs="9 8") as caller:
        caller.invite()
        assert await caller.final() == 488


async def test_a_call_never_lasts_for_ever(robot):
    robot.timing = Timing(**{**vars(FAST), "longest_call": 0.5})
    async with SipCaller(robot.port) as caller:
        caller.invite()
        await caller.final()
        await caller.until(lambda: caller.requests)
        (entry,) = await _logged(robot)
    assert entry["ended_by"] == "limit"


def test_a_missing_voice_is_noticed_before_the_first_call(tmp_path):
    with pytest.raises(FileNotFoundError, match="phone_tests.py voices"):
        RobotPhone(public_ip="127.0.0.1", port=0, media_port=0, user="robot", voices=tmp_path, log=tmp_path / "x")


def test_read_wav_gives_8k(voices):
    assert len(read_wav(next(voices.iterdir()))) == 2400


def test_a_recording_keeps_the_time_when_nothing_was_sent(monkeypatch):
    """LiveKit may send no packets while nobody speaks; the pause must still be in the recording."""
    from order_agent.evaltools.robot_phone import talk

    now = [100.0]
    monkeypatch.setattr(talk.time, "monotonic", lambda: now[0])
    call = talk.Talk(CASES["busy-once"].script, {}, FAST, keep_sound=True)
    packet = bytes([0x80, 0]) + bytes(10) + to_ulaw(np.full(160, 5000, np.int16))
    now[0] += 2.0
    for _ in range(10):
        now[0] += 0.02
        call.packet(packet)
    sound = np.concatenate(call.sound)
    assert len(sound) / 8000 == pytest.approx(2.2, abs=0.05) and not sound[:15000].any()


async def test_staff_say_hello_and_then_answer_every_turn(robot, tmp_path):
    robot._keep_sound = tmp_path / "staff"
    async with SipCaller(robot.port, "robot-staff") as caller:
        caller.invite()
        await caller.final()
        for _ in range(2):
            before = len(caller.heard)
            await asyncio.sleep(0.5)
            await caller.speak(0.2)
            await caller.until(lambda: np.any(np.abs(caller.heard[before + 4000:].astype(np.int32)) > 500))
        caller.send("BYE")
        (entry,) = await _logged(robot)
    script = CASES["staff"].script
    assert entry["lines_said"][:2] == [script.greeting, script.then]
    assert (tmp_path / "staff" / entry["sound"]).is_file()  # what they heard can be checked


@pytest.mark.parametrize("case, code", [("staff-busy", 486), ("staff-silent", 200)])
async def test_staff_who_are_of_no_use(robot, case, code):
    async with SipCaller(robot.port, f"robot-{case}") as caller:
        caller.invite()
        assert await caller.final() == code
        await asyncio.sleep(0.5)
        assert caller.loud_secs() == 0
        if code == 200:
            caller.send("BYE")
        (entry,) = await _logged(robot)
    assert entry["lines_said"] == []
