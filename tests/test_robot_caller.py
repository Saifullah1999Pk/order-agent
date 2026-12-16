"""The robot phone's calling side (spec 012 T023, FR-013): it logs in, asks, says goodbye, and is refused or hears busy.
Whole calls against a test line on 127.0.0.1."""

import asyncio
import json
from dataclasses import replace
import wave

import numpy as np
import pytest

from order_agent.evaltools.robot_phone import caller as calling
from order_agent.evaltools.robot_phone import sip
from order_agent.evaltools.robot_phone.audio import read_wav
from order_agent.evaltools.robot_phone.caller import RobotCaller
from order_agent.evaltools.robot_phone.scripts import CALLS, all_lines, voice_file
from order_agent.evaltools.robot_phone.talk import Timing
from sip_line import NUMBER, PASSWORD, USER, SipLine, header

FAST = Timing(turn_gap=0.2, min_turn=0.1, repeat_after=5.0, hang_up_after=3.0, longest_call=20.0, resend=0.05)


@pytest.fixture
def voices(tmp_path):
    folder = tmp_path / "voices"
    folder.mkdir()
    tone = (9000 * np.sin(np.arange(2400) / 2)).astype(np.int16)
    for line in all_lines(CALLS.values()):
        with wave.open(str(voice_file(folder, line)), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(8000)
            out.writeframes(tone.tobytes())
    return folder


@pytest.fixture
def robot(tmp_path, voices):
    def make(line, password=PASSWORD, **options) -> RobotCaller:
        return RobotCaller(domain=line.domain, number=NUMBER, user=USER, password=password, public_ip="127.0.0.1",
                           port=0, media_port=0, voices=voices, log=tmp_path / "caller.jsonl", sound=tmp_path / "sound",
                           **{"timing": FAST, "bind": "127.0.0.1", "answer_secs": 3.0, "between": 0.0, **options})
    return make


def _log(tmp_path) -> list[dict]:
    return [json.loads(line) for line in (tmp_path / "caller.jsonl").read_text(encoding="utf-8").splitlines()]


# --- messages


def test_the_login_is_the_one_of_the_standard():
    """RFC 2617's own example."""
    challenge = ('Digest realm="testrealm@host.com", qop="auth,auth-int", nonce="dcd98b7102dd2f0e8b11d0f600bfb0c093", '
                 'opaque="5ccc069c403ebaf9f0171e9517f40e41"')
    answer = sip.digest_answer(challenge, method="GET", uri="/dir/index.html", user="Mufasa", password="Circle Of Life",
                               cnonce="0a4f113b")
    assert 'response="6629fae49393a05397450978507c4ef1"' in answer and "Circle" not in answer
    assert 'opaque="5ccc069c403ebaf9f0171e9517f40e41"' in answer and "qop=auth," in answer


# --- whole calls


@pytest.mark.parametrize("qop", [True, False])
async def test_asks_each_question_after_the_far_end_and_waits_for_its_goodbye(tmp_path, robot, qop):
    async with SipLine(qop=qop) as line:
        calls = asyncio.ensure_future(robot(line).run(["ask"]))
        await line.until(lambda: "ACK" in line.methods() and line.media)
        await asyncio.sleep(0.5)
        for _ in range(len(CALLS["ask"].script.lines) + 1):  # the greeting, the answers, the goodbye
            await line.speak(0.3)
            await asyncio.sleep(0.6)
        assert not calls.done()  # it never hangs up first
        line.hang_up()
        await calls
        await line.until(lambda: any(r.startswith("SIP/2.0 200") for r in line.requests))
    (entry,) = _log(tmp_path)
    assert (entry["case"], entry["result"], entry["ended_by"]) == ("ask", "answered", "far_end")
    assert entry["lines_said"] == list(CALLS["ask"].script.lines) and entry["turns_heard"] >= 4
    assert entry["talk_secs"] > 3 and entry["reply_secs"] < 2
    heard = read_wav(tmp_path / "sound" / entry["sound"])
    assert np.count_nonzero(np.abs(heard.astype(np.int32)) > 500) / 8000 > 1.0
    invites = [r for r in line.requests if r.startswith("INVITE")]
    assert len({header(r, "Call-ID") for r in invites}) == 1  # the login belongs to this call
    assert [header(r, "CSeq") for r in invites] == ["1 INVITE", "2 INVITE"]
    assert line.heard_packets > 50


async def test_the_answer_is_acknowledged_along_the_recorded_route(tmp_path, robot):
    async with SipLine() as line:
        calls = asyncio.ensure_future(robot(line).run(["hang-up"]))
        await line.until(lambda: line.media)
        await line.speak(0.3)
        await asyncio.sleep(0.8)
        speaking = asyncio.ensure_future(line.speak(3))
        await calls
        speaking.cancel()
    last_ack = [r for r in line.requests if r.startswith("ACK")][-1]
    bye = next(r for r in line.requests if r.startswith("BYE"))
    for request in (last_ack, bye):
        assert request.split()[1] == f"sip:livekit@127.0.0.1:{line.port}"
        routes = [r for r in request.split("\r\n") if r.startswith("Route")]
        assert routes == [f"Route: <sip:127.0.0.1:{line.port};lr>", "Route: <sip:127.0.0.1;lr>"]
        assert header(request, "To").endswith(";tag=line")
    assert line.methods().count("BYE") == 1  # its 200 stopped the resending
    (entry,) = _log(tmp_path)
    assert entry["ended_by"] == "robot" and len(entry["lines_said"]) == 1


async def test_a_wrong_password_is_refused_and_never_the_real_one(tmp_path, robot):
    async with SipLine() as line:
        await robot(line).run(["wrong-password"])
        assert line.methods() == ["INVITE", "ACK", "INVITE", "ACK"]
    (entry,) = _log(tmp_path)
    assert (entry["case"], entry["result"], entry["code"], entry["talk_secs"]) == ("wrong-password", "refused", 401, 0)


async def test_two_callers_at_once_the_second_hears_busy(tmp_path, robot):
    async with SipLine() as line:
        calls = asyncio.ensure_future(robot(line).run(["busy"]))
        await line.until(lambda: line.media)
        assert line.methods().count("INVITE") == 2  # the second calls only once the first is talking
        await line.speak(0.3)
        await line.until(lambda: line.methods().count("INVITE") == 4)
        await asyncio.sleep(0.5)
        line.hang_up()
        await calls
    busy, first = _log(tmp_path)
    assert (busy["case"], busy["result"], busy["code"]) == ("busy", "busy", 486) and busy["reply_secs"] < 2
    assert (first["case"], first["result"], first["ended_by"]) == ("ask", "answered", "far_end")


async def test_a_silent_caller_says_nothing_and_stays(tmp_path, robot):
    async with SipLine() as line:
        calls = asyncio.ensure_future(robot(line).run(["silent"]))
        await line.until(lambda: line.media)
        await line.speak(0.3)
        await asyncio.sleep(0.6)
        assert not calls.done()
        line.hang_up()
        await calls
    (entry,) = _log(tmp_path)
    assert entry["lines_said"] == [] and entry["turns_heard"] == 1 and entry["ended_by"] == "far_end"


async def test_a_lost_invite_is_sent_again(tmp_path, robot):
    async with SipLine(lose=2) as line:
        await robot(line, password="wrong-wrong-wrong").run(["wrong-password"])
    assert _log(tmp_path)[0]["result"] == "refused"


async def test_nobody_answers_the_robot_gives_up(tmp_path, robot):
    async with SipLine(rings_only=True) as line:
        await robot(line, answer_secs=0.3).run(["ask"])
        assert "CANCEL" in line.methods()
    (entry,) = _log(tmp_path)
    assert (entry["result"], entry["talk_secs"]) == ("no_answer", 0)


async def test_a_call_never_lasts_for_ever(tmp_path, robot):
    async with SipLine() as line:
        await robot(line, timing=Timing(**{**vars(FAST), "longest_call": 0.5})).run(["silent"])
        assert "BYE" in line.methods()
    assert _log(tmp_path)[0]["ended_by"] == "limit"


# --- the command


def test_the_password_comes_from_the_environment_only(tmp_path, monkeypatch, capsys):
    made = []

    class Fake:
        def __init__(self, **options):
            made.append(options)

        async def run(self, cases):
            made.append(cases)

    monkeypatch.setattr(calling, "RobotCaller", Fake)
    base = ["--domain", "x.sip.example.com", "--public-ip", "203.0.113.5", "--number", "helpline", "--user", "caller"]
    monkeypatch.delenv("ORDER_AGENT_LINE_PASSWORD", raising=False)
    with pytest.raises(SystemExit, match="ORDER_AGENT_LINE_PASSWORD"):
        calling.main(base)
    monkeypatch.setenv("ORDER_AGENT_LINE_PASSWORD", PASSWORD)
    calling.main(base)
    assert made[0]["password"] == PASSWORD and made[1] == ["ask", "wrong-password", "busy", "hang-up", "silent"]  # without staff
    calling.main([*base, "--cases", "busy"])
    assert made[-1] == ["busy"]
    with pytest.raises(SystemExit):
        calling.main([*base, "--cases", "nope"])
    with pytest.raises(SystemExit):
        calling.main([*base, "--password", "x"])
    assert PASSWORD not in "".join(capsys.readouterr())


async def test_the_password_is_in_no_log_and_no_output(tmp_path, robot, capsys):
    async with SipLine() as line:
        await robot(line, answer_secs=0.3, timing=Timing(**{**vars(FAST), "longest_call": 0.2})).run(["ask"])
    assert PASSWORD not in (tmp_path / "caller.jsonl").read_text() + "".join(capsys.readouterr())


# --- asking for a person


async def test_a_caller_who_wants_a_person_talks_to_whoever_comes(tmp_path, robot):
    async with SipLine() as line:
        calls = asyncio.ensure_future(robot(line).run(["person"]))
        await line.until(lambda: line.media)
        while not calls.done():  # greeting, "one moment", the person, and so on
            await line.speak(0.3)
            await asyncio.sleep(0.5)
        assert "BYE" in line.methods()  # this caller ends the call
    (entry,) = _log(tmp_path)
    script = CALLS["person"].script
    assert entry["lines_said"][0] == script.lines[0] and entry["lines_said"].count(script.then) >= 3
    assert entry["ended_by"] == "robot"


async def test_the_next_question_comes_also_when_two_turns_sounded_like_one(tmp_path, robot, monkeypatch):
    """Busy staff are noticed within a second: "One moment please" and "nobody is free" may run together."""
    script = CALLS["person-nobody"].script
    monkeypatch.setitem(CALLS, "person-nobody", calling.Case("person-nobody", script=replace(script, patience=0.6)))
    async with SipLine() as line:
        calls = asyncio.ensure_future(robot(line).run(["person-nobody"]))
        await line.until(lambda: line.media)
        await line.speak(0.3)
        await asyncio.sleep(0.6)
        await line.speak(0.3)  # both lines in one turn, and then nothing more
        await asyncio.sleep(2.5)
        line.hang_up()
        await calls
    (entry,) = _log(tmp_path)
    assert entry["lines_said"][:2] == [script.lines[0], script.lines[2]]


async def test_a_caller_who_gives_up_while_staff_ring(tmp_path, robot):
    async with SipLine() as line:
        calls = asyncio.ensure_future(robot(line, timing=Timing(**{**vars(FAST), "hang_up_after": 0.5})).run(
            ["person-hang-up"]))
        await line.until(lambda: line.media)
        for _ in range(2):
            await line.speak(0.3)
            await asyncio.sleep(0.6)
        await calls
        assert "BYE" in line.methods()
    (entry,) = _log(tmp_path)
    assert entry["lines_said"] == [CALLS["person-hang-up"].script.lines[0]] and entry["ended_by"] == "robot"


async def test_a_caller_who_changes_their_mind_during_one_moment_please(tmp_path, robot):
    async with SipLine() as line:
        calls = asyncio.ensure_future(robot(line).run(["person-early-hang-up"]))
        await line.until(lambda: line.media)
        await line.speak(0.3)
        await asyncio.sleep(0.6)
        speaking = asyncio.ensure_future(line.speak(3))  # "One moment please"
        await calls
        assert not speaking.done()
        speaking.cancel()
    (entry,) = _log(tmp_path)
    assert entry["lines_said"] == [CALLS["person"].script.lines[0]] and entry["ended_by"] == "robot"
