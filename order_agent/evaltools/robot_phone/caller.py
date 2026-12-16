"""The robot phone's calling side (spec 012 T023): it phones the help line as a customer would, with the line's login, plays
a case's script and writes one JSON line per call to its own log. On the machine with a public address, while testing:

    uv run python -m order_agent.evaltools.robot_phone.caller --domain <project>.sip.livekit.cloud \\
        --public-ip 203.0.113.5 --number helpline-test --user caller --voices voices --log caller.jsonl --sound heard

The password is read from ORDER_AGENT_LINE_PASSWORD and from nowhere else, and is never printed. UDP --port (5070) and
--media-port (5080) must be open; the second caller of the case "busy" uses the two ports after the next (5072, 5082)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import socket
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from order_agent.evaltools.robot_phone import sip
from order_agent.evaltools.robot_phone.audio import read_wav, write_wav
from order_agent.evaltools.robot_phone.scripts import CALLS, NEED_STAFF, Case, all_lines, voice_file
from order_agent.evaltools.robot_phone.talk import Talk, Timing, Udp, resend

PASSWORD = "ORDER_AGENT_LINE_PASSWORD"
ANSWER_SECS = 50.0  # the line rings for 40 s at most
BETWEEN_SECS = 8.0  # the line is freed, and the agent loads its speech models for the next call
# The help line looks things up between two sentences, which takes longer than a restaurant's pause for breath.
TIMING = Timing(turn_gap=3.0)


class _Call:
    """One call from the robot, from its first INVITE to its line in the log."""

    def __init__(self, robot: RobotCaller, case: Case, *, second: bool = False) -> None:
        self._robot, self._case, self._timing = robot, case, robot.timing
        self._step = 2 if second else 0  # two callers at once need ports of their own
        self._password = robot.password if case.name != "wrong-password" else secrets.token_urlsafe(16)
        self._sending: asyncio.Task | None = None  # what is sent until it is answered
        self._final: asyncio.Future = asyncio.get_running_loop().create_future()
        self._bye_taken = asyncio.Event()
        self._hung_up = asyncio.Event()  # by the far end
        self._invite = b""
        self._asked_login = False
        self.talk: Talk | None = None

    async def run(self) -> None:
        robot, loop = self._robot, asyncio.get_running_loop()
        started, dialled = datetime.now(timezone.utc), time.monotonic()
        self._line = await robot.address()
        port, media_port = (p and p + self._step for p in (robot.port, robot.media_port))  # 0: any free one
        self._sip, _ = await loop.create_datagram_endpoint(lambda: Udp(self._on_sip), (robot.bind, port))
        self._rtp, _ = await loop.create_datagram_endpoint(lambda: Udp(self._on_rtp), (robot.bind, media_port))
        self._sdp = sip.sdp_answer(robot.public_ip, self._rtp.get_extra_info("sockname")[1])
        self._dialog = sip.Dialog(f"sip:{robot.number}@{robot.domain}", robot.public_ip,
                                  self._sip.get_extra_info("sockname")[1])
        try:
            self._send_invite()
            try:
                answer = await asyncio.wait_for(asyncio.shield(self._final), robot.answer_secs)
            except asyncio.TimeoutError:
                self._sip.sendto(self._dialog.cancel(), self._line)
                await asyncio.sleep(self._timing.resend)
                if self._final.done() and self._final.result().status == 200:  # picked up at that very moment
                    await self._hang_up()
                self._log(started, "no_answer", 0, robot.answer_secs)
                return
            replied = time.monotonic() - dialled
            if answer.status != 200:
                result = {486: "busy", 401: "refused", 403: "refused", 407: "refused"}.get(answer.status, "fault")
                self._log(started, result, answer.status, replied)
                return
            ended_by = await self._talk(answer)
            self._log(started, "answered", 200, replied, ended_by)
        finally:
            self._stop_sending()
            await asyncio.sleep(self._timing.resend / 2)  # the last answer is out
            self._sip.close()
            self._rtp.close()

    async def _talk(self, answer: sip.Message) -> str:
        media = sip.media_address(answer.body)
        ended_by = "robot"
        if media is not None and self._case.script is not None:
            self.talk = Talk(self._case.script, self._robot.voices, self._timing, keep_sound=True)
            playing = asyncio.ensure_future(self.talk.play(lambda packet: self._rtp.sendto(packet, media)))
            hung_up = asyncio.ensure_future(self._hung_up.wait())
            await asyncio.wait({playing, hung_up}, return_when=asyncio.FIRST_COMPLETED)
            ended_by = "far_end" if hung_up.done() else playing.result()
            for unfinished in (playing, hung_up):
                unfinished.cancel()
            await asyncio.gather(playing, hung_up, return_exceptions=True)
        if not self._hung_up.is_set():
            await self._hang_up()
        return ended_by

    async def _hang_up(self) -> None:
        self._send_until_answered(self._dialog.bye())
        try:
            await asyncio.wait_for(self._bye_taken.wait(), 5.0)
        except asyncio.TimeoutError:
            print("Nobody confirmed that the robot hung up", flush=True)

    # --- SIP

    def _send_invite(self, login: str = "") -> None:
        self._invite = self._dialog.invite(self._sdp, login)
        self._send_until_answered(self._invite)

    def _send_until_answered(self, message: bytes) -> None:
        self._stop_sending()
        self._sending = asyncio.ensure_future(resend(lambda _n: self._sip.sendto(message, self._line), self._timing.resend))

    def _stop_sending(self) -> None:
        if self._sending is not None:
            self._sending.cancel()

    def _on_sip(self, data: bytes, addr) -> None:
        message = sip.parse(data)
        if message is None or message.header("call-id") != self._dialog.call_id:
            return  # not of this call: no reply
        if not message.status:
            self._on_request(message, addr)
        elif message.header("cseq").endswith("BYE"):
            self._stop_sending()
            self._bye_taken.set()
        elif message.header("cseq") == f"{self._dialog.cseq} INVITE":
            self._on_answer(message, addr)

    def _on_request(self, message: sip.Message, addr) -> None:
        if message.method == "ACK":
            return
        sdp = self._sdp if message.method == "INVITE" else ""  # a new offer within the call changes nothing here
        self._sip.sendto(sip.response(message, 200, "OK", tag=self._dialog.tag, contact=self._dialog.contact, sdp=sdp), addr)
        if message.method == "BYE":
            self._hung_up.set()

    def _on_answer(self, answer: sip.Message, addr) -> None:
        self._stop_sending()
        if answer.status < 200:
            return
        if answer.status == 200:
            self._dialog.answered(answer)
            self._sip.sendto(self._dialog.ack(answer), addr)
        else:
            self._sip.sendto(self._dialog.ack(answer), self._line)
        if self._final.done():
            return  # our ACK got lost and the answer came again
        challenge = answer.header("proxy-authenticate") or answer.header("www-authenticate")
        if answer.status in (401, 407) and challenge and not self._asked_login:
            self._asked_login = True
            self._send_invite(("Proxy-" if answer.status == 407 else "") + "Authorization: " + sip.digest_answer(
                challenge, method="INVITE", uri=self._dialog.uri, user=self._robot.user, password=self._password))
            return
        self._final.set_result(answer)

    def _on_rtp(self, data: bytes, _addr) -> None:
        if self.talk is not None:
            self.talk.packet(data)

    # --- the log

    def _log(self, started: datetime, result: str, code: int, reply_secs: float, ended_by: str = "") -> None:
        talk, robot, sound = self.talk, self._robot, ""
        if talk is not None and talk.sound:
            sound = f"{started:%Y%m%d-%H%M%S}-{self._case.name}.wav"
            robot.sound.mkdir(parents=True, exist_ok=True)
            write_wav(robot.sound / sound, np.concatenate(talk.sound))
        entry = {
            "case": self._case.name, "started_at": started.isoformat(), "ended_at": datetime.now(timezone.utc).isoformat(),
            "result": result, "code": code, "reply_secs": round(reply_secs, 2), "ended_by": ended_by,
            "talk_secs": round(talk.secs, 1) if talk else 0, "turns_heard": talk.turns if talk else 0,
            "heard_secs": round(talk.heard_secs, 2) if talk else 0, "lines_said": talk.said if talk else [], "sound": sound,
        }
        robot.log.parent.mkdir(parents=True, exist_ok=True)
        with robot.log.open("a", encoding="utf-8") as log:
            log.write(json.dumps(entry) + "\n")
        print(f"{self._case.name}: {result} {ended_by}".rstrip(), flush=True)


class RobotCaller:
    def __init__(self, *, domain: str, number: str, user: str, password: str, public_ip: str, port: int, media_port: int,
                 voices: Path, log: Path, sound: Path, timing: Timing = TIMING, bind: str = "0.0.0.0",
                 answer_secs: float = ANSWER_SECS, between: float = BETWEEN_SECS) -> None:
        self.domain, self.number, self.user, self.password = domain, number, user, password
        self.public_ip, self.port, self.media_port, self.bind = public_ip, port, media_port, bind
        self.log, self.sound, self.timing = Path(log), Path(sound), timing
        self.answer_secs, self._between = answer_secs, between
        lines = all_lines(CALLS.values())
        if missing := [line for line in lines if not voice_file(voices, line).is_file()]:
            raise FileNotFoundError(f"{len(missing)} line(s) have no voice in {voices}; make them with: "
                                    "uv run python phone_tests.py voices")
        self.voices = {line: read_wav(voice_file(voices, line)) for line in lines}

    async def address(self) -> tuple[str, int]:
        host, _, port = self.domain.partition(":")
        found = await asyncio.get_running_loop().getaddrinfo(host, int(port or 5060), family=socket.AF_INET,
                                                             type=socket.SOCK_DGRAM)
        return found[0][4]

    async def run(self, cases: list[str]) -> None:
        """Makes these calls, one after the other."""
        for number, case in enumerate(cases):
            if number:
                await asyncio.sleep(self._between)
            if case == "busy":
                await self._two_at_once()
            else:
                await _Call(self, CALLS[case]).run()

    async def _two_at_once(self) -> None:
        """A whole call, and a second caller in the middle of it, who must hear the busy signal."""
        first = _Call(self, CALLS["ask"])
        going_on = asyncio.ensure_future(first.run())
        while not going_on.done() and (first.talk is None or not first.talk.turns):
            await asyncio.sleep(0.05)
        if not going_on.done():
            await _Call(self, CALLS["busy"], second=True).run()
        await going_on


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="robot_phone.caller", description="A scripted test customer for the help line")
    parser.add_argument("--domain", required=True, help="the LiveKit project's SIP address")
    parser.add_argument("--public-ip", required=True, help="the address this machine is reached at")
    parser.add_argument("--number", default=os.environ.get("ORDER_AGENT_LINE_NAME"), help="the line's name")
    parser.add_argument("--user", default=os.environ.get("ORDER_AGENT_LINE_USER"), help="the line's user name")
    parser.add_argument("--port", type=int, default=5070, help="UDP port for SIP")
    parser.add_argument("--media-port", type=int, default=5080, help="UDP port for the sound")
    parser.add_argument("--cases", default=",".join(case for case in CALLS if case not in NEED_STAFF),
                        help=f"separated by commas; there are: {', '.join(CALLS)} (the last three need a staff phone)")
    parser.add_argument("--voices", type=Path, default=Path("voices"), help="the folder phone_tests.py voices made")
    parser.add_argument("--log", type=Path, default=Path("caller.jsonl"), help="one JSON line per call is added to it")
    parser.add_argument("--sound", type=Path, default=Path("heard"), help="a folder for what was heard on each call")
    args = parser.parse_args(argv)
    cases = [case.strip() for case in args.cases.split(",") if case.strip()]
    if unknown := [case for case in cases if case not in CALLS]:
        parser.error(f"unknown case(s): {', '.join(unknown)}; there are: {', '.join(CALLS)}")
    if not args.number or not args.user:
        parser.error("--number and --user are needed (or ORDER_AGENT_LINE_NAME and ORDER_AGENT_LINE_USER)")
    password = os.environ.get(PASSWORD)
    if not password:
        raise SystemExit(f"Set {PASSWORD} in the environment first")
    robot = RobotCaller(domain=args.domain, number=args.number, user=args.user, password=password,
                        public_ip=args.public_ip, port=args.port, media_port=args.media_port, voices=args.voices,
                        log=args.log, sound=args.sound)
    asyncio.run(robot.run(cases))


if __name__ == "__main__":
    main()
