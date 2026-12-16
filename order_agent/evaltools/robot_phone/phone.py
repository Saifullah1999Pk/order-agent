"""The robot phone itself: answers SIP calls over UDP, plays a case's script, and writes one JSON line per call to its own
log, which the phone tests compare with our records (spec 012 T012, SC-005).

It is made to sit on a public address for a short while. It answers only calls to its own user names; everything else
that arrives is dropped without a reply, so a scanner learns nothing. Behind a 1:1 NAT it listens on every local
address and advertises the public one."""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from order_agent.evaltools.robot_phone import sip
from order_agent.evaltools.robot_phone.audio import (
    PACKET,
    PACKET_SECS,
    SILENCE,
    FarEnd,
    beep,
    from_ulaw,
    read_wav,
    to_ulaw,
    write_wav,
)
from order_agent.evaltools.robot_phone.scripts import Case, Script, all_lines, case_of, voice_file

BUSY_ONCE_SECS = 180.0  # "busy once": a call within this time after the busy one is its retry, and is answered


@dataclass
class Timing:
    ring: float = 1.5  # before it answers
    before_greeting: float = 0.6
    min_turn: float = 0.8  # the agent's "Okay." is shorter than this and gets no answer
    turn_gap: float = 1.6  # longer than the agent's pauses between two sentences
    repeat_after: float = 25.0  # nobody answered our last line: say it again
    hang_up_after: float = 12.0  # hang-up case: it goes even if the far end says next to nothing
    longest_call: float = 240.0
    resend: float = 0.5  # SIP's T1: the first wait before an unanswered message is sent again


class _Udp(asyncio.DatagramProtocol):
    def __init__(self, received) -> None:
        self._received = received

    def datagram_received(self, data: bytes, addr) -> None:
        self._received(data, addr)

    def error_received(self, exc: Exception) -> None:
        pass  # the other side closed its port; the call's own limits deal with that


class _Call:
    """One call to the robot, from its INVITE to its line in the log."""

    def __init__(self, invite: sip.Message, addr, case: Case) -> None:
        self.invite, self.addr, self.case = invite, addr, case
        self.tag = secrets.token_hex(6)
        self.started = datetime.now(timezone.utc)
        self.answered: float | None = None  # time.monotonic()
        self.last_response = b""
        self.resending: asyncio.Task | None = None
        self.playing: asyncio.Task | None = None
        self.bye_taken = asyncio.Event()
        self.over = False
        self.said: list[str] = []
        self.turns = 0
        self.far: FarEnd | None = None
        self.sound: list[np.ndarray] = []


class RobotPhone:
    def __init__(self, *, public_ip: str, port: int, media_port: int, user: str, voices: Path, log: Path,
                 timing: Timing | None = None, bind: str = "0.0.0.0", keep_sound: Path | None = None) -> None:
        self.public_ip, self.port, self.media_port, self.user = public_ip, port, media_port, user
        self.log_path = Path(log)
        self.timing = timing or Timing()
        self._bind = bind
        self._keep_sound = keep_sound
        missing = [line for line in all_lines() if not voice_file(voices, line).is_file()]
        if missing:
            raise FileNotFoundError(f"{len(missing)} line(s) have no voice in {voices}; make them with: "
                                    "uv run python phone_tests.py voices")
        self._voices = {line: read_wav(voice_file(voices, line)) for line in all_lines()}
        self._calls: dict[str, _Call] = {}  # by Call-ID
        self._busy_since: dict[str, float] = {}
        self._tasks: set[asyncio.Task] = set()
        self._sip: asyncio.DatagramTransport | None = None
        self._rtp: asyncio.DatagramTransport | None = None

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self._sip, _ = await loop.create_datagram_endpoint(lambda: _Udp(self._on_sip), (self._bind, self.port))
        self._rtp, _ = await loop.create_datagram_endpoint(lambda: _Udp(self._on_rtp), (self._bind, self.media_port))
        self.port = self._sip.get_extra_info("sockname")[1]
        self.media_port = self._rtp.get_extra_info("sockname")[1]

    async def stop(self) -> None:
        for call in self._calls.values():
            if not call.over:
                self._send_bye(call)
                self._over(call, "answered" if call.answered is not None else "stopped", "robot")
        await asyncio.sleep(self.timing.resend / 2)  # the BYE is out
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._sip.close()
        self._rtp.close()

    # --- SIP

    def _on_sip(self, data: bytes, addr) -> None:
        message = sip.parse(data)
        if message is None:
            return
        call = self._calls.get(message.header("call-id"))
        if message.status:
            if call is not None and message.status >= 200 and message.header("cseq").endswith("BYE"):
                call.bye_taken.set()
        elif message.method == "INVITE":
            self._on_invite(message, addr, call)
        elif call is None:
            return  # not a call of ours: no reply
        elif message.method == "ACK":
            self._stop_resending(call)
        elif message.method == "CANCEL":
            self._reply(call, message, 200, "OK", addr)
            if not call.over and call.answered is None:
                self._final(call, 487, "Request Terminated")
                self._over(call, "cancelled")
        elif message.method == "BYE":
            self._reply(call, message, 200, "OK", addr)
            self._stop_resending(call)
            self._over(call, "answered", "far_end")
        else:  # OPTIONS, UPDATE, INFO within the call
            self._reply(call, message, 200, "OK", addr)

    def _on_invite(self, message: sip.Message, addr, call: _Call | None) -> None:
        if call is not None:
            if message.cseq == call.invite.cseq:  # sent again: our answer got lost
                self._sip.sendto(call.last_response, addr)
            elif not call.over:  # a new offer within the call changes nothing here
                self._reply(call, message, 200, "OK", addr, sip.sdp_answer(self.public_ip, self.media_port))
            return
        case = case_of(message.user, self.user)
        if case is None:
            print("An INVITE that is not for this phone was ignored", flush=True)
            return
        call = self._calls[message.header("call-id")] = _Call(message, addr, case)
        print(f"INVITE: {case.name}", flush=True)
        self._provisional(call, 100, "Trying")
        if any(other is not call and not other.over for other in self._calls.values()):
            self._refuse(call, 486, "Busy Here", "busy")
            return
        self._provisional(call, 180, "Ringing")
        if case.answer == "busy" or (case.busy_first and self._busy_this_time(message.user)):
            self._refuse(call, 486, "Busy Here", "busy")
        elif case.answer == "declined":
            self._refuse(call, 603, "Decline", "declined")
        elif case.answer == "no_answer":
            call.playing = self._task(self._ring_out(call))
        elif (media := sip.media_address(message.body)) is None:
            self._refuse(call, 488, "Not Acceptable Here", "fault")
        else:
            call.playing = self._task(self._answer(call, media))

    def _busy_this_time(self, user: str) -> bool:
        now = time.monotonic()
        before = self._busy_since.pop(user, None)
        if before is not None and now - before < BUSY_ONCE_SECS:
            return False
        self._busy_since[user] = now
        return True

    @property
    def _contact(self) -> str:
        return f"sip:{self.user}@{self.public_ip}:{self.port}"

    def _reply(self, call: _Call, request: sip.Message, code: int, reason: str, addr, sdp: str = "") -> None:
        self._sip.sendto(sip.response(request, code, reason, tag=call.tag, contact=self._contact, sdp=sdp), addr)

    def _provisional(self, call: _Call, code: int, reason: str) -> None:
        call.last_response = sip.response(call.invite, code, reason, tag=call.tag, contact=self._contact)
        self._sip.sendto(call.last_response, call.addr)

    def _final(self, call: _Call, code: int, reason: str, sdp: str = "") -> None:
        """The answer to the INVITE, sent until the caller's ACK arrives."""
        call.last_response = sip.response(call.invite, code, reason, tag=call.tag, contact=self._contact, sdp=sdp)
        call.resending = self._task(self._resend(lambda _n: self._sip.sendto(call.last_response, call.addr)))

    def _refuse(self, call: _Call, code: int, reason: str, result: str) -> None:
        self._final(call, code, reason)
        self._over(call, result)

    async def _resend(self, send) -> None:
        wait = self.timing.resend
        for number in range(10):
            send(number)
            await asyncio.sleep(wait)
            wait = min(wait * 2, 4.0)

    def _stop_resending(self, call: _Call) -> None:
        if call.resending is not None:
            call.resending.cancel()

    def _send_bye(self, call: _Call) -> None:
        """Hang up. It goes where the INVITE came from; if nobody confirms, also where the recorded route points."""
        if call.answered is None:
            return
        message = sip.bye(call.invite, tag=call.tag, via=f"{self.public_ip}:{self.port}")
        places = list(dict.fromkeys(p for p in (call.addr, sip.route_address(call.invite)) if p))

        async def until_taken() -> None:
            sending = asyncio.ensure_future(self._resend(
                lambda number: self._sip.sendto(message, places[number % len(places)])))
            taken = asyncio.ensure_future(call.bye_taken.wait())
            try:
                await asyncio.wait({sending, taken}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                sending.cancel()
                taken.cancel()

        self._task(until_taken())

    def _task(self, work) -> asyncio.Task:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # --- the call

    async def _ring_out(self, call: _Call) -> None:
        await asyncio.sleep(self.timing.longest_call)
        self._refuse(call, 480, "Temporarily Unavailable", "cancelled")

    async def _answer(self, call: _Call, media: tuple[str, int]) -> None:
        await asyncio.sleep(self.timing.ring)
        call.far = FarEnd(min_turn=self.timing.min_turn, turn_gap=self.timing.turn_gap)
        call.answered = time.monotonic()
        self._final(call, 200, "OK", sip.sdp_answer(self.public_ip, self.media_port))
        ended_by = await self._play(call, media)
        self._send_bye(call)
        self._over(call, "answered", ended_by)

    async def _play(self, call: _Call, media: tuple[str, int]) -> str:
        """Sends sound every 20 ms, speech or silence, until the script or the time limit ends the call; who ended it."""
        timing, script, far = self.timing, call.case.script, call.far
        start = own_end = call.answered  # own_end: when our last line ended
        waiting = b""  # speech not sent yet
        sequence, stamp, source = secrets.randbelow(2**15), secrets.randbelow(2**31), secrets.token_bytes(4)
        tick = 0
        while (now := time.monotonic()) - start <= timing.longest_call:
            if script.hang_up_in_turn == call.turns + 1 and not waiting and (
                    far.speaking() or now - own_end > timing.hang_up_after):
                return "robot"
            if not waiting:
                if not call.said:
                    if now - start >= timing.before_greeting:
                        waiting = self._say(call, script.greeting, script.beep)
                elif far.finished(now):
                    call.turns += 1
                    far.reset()
                    waiting = self._next_line(call, script)
                elif script.then and min(now - own_end, far.quiet_secs(now)) > timing.repeat_after:
                    waiting = self._say(call, call.said[-1])
            packet, waiting = waiting[:PACKET], waiting[PACKET:]
            if packet and not waiting:
                far.reset()  # what it said while we were speaking was talked over
                own_end = now
            header = (bytes([0x80, 0]) + (sequence % 2**16).to_bytes(2, "big") + (stamp % 2**32).to_bytes(4, "big")
                      + source)
            self._rtp.sendto(header + packet.ljust(PACKET, SILENCE), media)
            sequence, stamp, tick = sequence + 1, stamp + PACKET, tick + 1
            await asyncio.sleep(max(0.0, start + tick * PACKET_SECS - time.monotonic()))
        return "limit"

    def _say(self, call: _Call, line: str, then_beep: bool = False) -> bytes:
        call.said.append(line)
        return to_ulaw(np.concatenate([self._voices[line], beep()]) if then_beep else self._voices[line])

    def _next_line(self, call: _Call, script: Script) -> bytes:
        line = script.lines[call.turns - 1] if call.turns <= len(script.lines) else script.then
        return self._say(call, line) if line else b""

    def _on_rtp(self, data: bytes, _addr) -> None:
        if len(data) <= 12 or data[0] >> 6 != 2 or data[1] & 0x7F != 0:
            return  # not sound in PCMU
        call = next((c for c in self._calls.values() if c.answered is not None and not c.over), None)
        if call is not None:
            samples = from_ulaw(data[12 + 4 * (data[0] & 0x0F):])
            call.far.heard(samples, time.monotonic())
            if self._keep_sound is not None:
                call.sound.append(samples)

    def _over(self, call: _Call, result: str, ended_by: str = "") -> None:
        if call.over:
            return
        call.over = True
        if call.playing is not None and call.playing is not asyncio.current_task():
            call.playing.cancel()
        entry = {
            "case": call.case.name, "started_at": call.started.isoformat(),
            "ended_at": datetime.now(timezone.utc).isoformat(), "result": result, "ended_by": ended_by,
            "talk_secs": round(time.monotonic() - call.answered, 1) if call.answered is not None else 0,
            "turns_heard": call.turns, "heard_secs": round(call.far.voiced_secs, 2) if call.far else 0,
            "lines_said": call.said,
        }
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as log:
            log.write(json.dumps(entry) + "\n")
        print(f"{call.case.name}: {result} {ended_by}", flush=True)
        if call.sound:
            self._keep_sound.mkdir(parents=True, exist_ok=True)
            write_wav(self._keep_sound / f"{call.started:%Y%m%d-%H%M%S}-{call.case.name}.wav", np.concatenate(call.sound))
            call.sound = []
