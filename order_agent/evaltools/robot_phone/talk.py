"""What the robot phone does on an answered call, whoever called: it plays its script's lines, each after the far end's
turn, in sound packets of 20 ms, and listens."""

from __future__ import annotations

import asyncio
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

import numpy as np

from order_agent.evaltools.robot_phone.audio import PACKET, PACKET_SECS, RATE, SILENCE, FarEnd, beep, from_ulaw, to_ulaw
from order_agent.evaltools.robot_phone.scripts import Script


PAUSE_SECS = 0.2  # packets missing for longer than this are a pause, not jitter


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


class Udp(asyncio.DatagramProtocol):
    def __init__(self, received) -> None:
        self._received = received

    def datagram_received(self, data: bytes, addr) -> None:
        self._received(data, addr)

    def error_received(self, exc: Exception) -> None:
        pass  # the other side closed its port; the call's own limits deal with that


async def resend(send: Callable[[int], object], first_wait: float) -> None:
    """Sends a SIP message, and again until this is cancelled: UDP may lose it. ``send`` gets the number of the try."""
    wait = first_wait
    for number in range(10):
        send(number)
        await asyncio.sleep(wait)
        wait = min(wait * 2, 4.0)


class Talk:
    """One answered call, from now on."""

    def __init__(self, script: Script, voices: Mapping[str, np.ndarray], timing: Timing, *, keep_sound: bool) -> None:
        self._script, self._voices, self._timing, self._keep_sound = script, voices, timing, keep_sound
        self._far = FarEnd(min_turn=timing.min_turn, turn_gap=timing.turn_gap)
        self._answered = time.monotonic()
        self.said: list[str] = []
        self.turns = 0  # of the far end
        self.sound: list[np.ndarray] = []  # what was heard, from the pickup on
        self._kept = 0  # samples in it

    @property
    def secs(self) -> float:
        return time.monotonic() - self._answered

    @property
    def heard_secs(self) -> float:
        return self._far.voiced_secs

    def packet(self, data: bytes) -> None:
        """A packet from the far end."""
        if len(data) <= 12 or data[0] >> 6 != 2 or data[1] & 0x7F != 0:
            return  # not sound in PCMU
        samples = from_ulaw(data[12 + 4 * (data[0] & 0x0F):])
        self._far.heard(samples, time.monotonic())
        if self._keep_sound:
            missing = int(self.secs * RATE) - self._kept - len(samples)
            if missing > PAUSE_SECS * RATE:  # nothing is sent while nobody speaks: the recording keeps the time
                self._keep(np.zeros(missing, np.int16))
            self._keep(samples)

    def _keep(self, samples: np.ndarray) -> None:
        self.sound.append(samples)
        self._kept += len(samples)

    async def play(self, send: Callable[[bytes], object]) -> str:
        """Sends sound every 20 ms, speech or silence, until the script or the time limit ends the call; who ended it."""
        timing, script, far = self._timing, self._script, self._far
        start = own_end = self._answered  # own_end: when our last line ended
        waiting = b""  # speech not sent yet
        sequence, stamp, source = secrets.randbelow(2**15), secrets.randbelow(2**31), secrets.token_bytes(4)
        tick = 0
        while (now := time.monotonic()) - start <= timing.longest_call:
            if script.hang_up_in_turn == self.turns + 1 and not waiting and (
                    far.speaking() or now - own_end > timing.hang_up_after):
                return "robot"
            if not waiting:
                if script.greeting and not self.said:
                    if now - start >= timing.before_greeting:
                        waiting = self._say(script.greeting, script.beep)
                elif far.finished(now):
                    self.turns += 1
                    far.reset()
                    waiting = self._next_line()
                elif script.patience and self.turns < len(script.lines) and min(
                        now - own_end, far.quiet_secs(now)) > script.patience:
                    self.turns += 1
                    waiting, own_end = self._next_line(), now
                elif script.then and min(now - own_end, far.quiet_secs(now)) > timing.repeat_after:
                    waiting = self._say(self.said[-1])
            packet, waiting = waiting[:PACKET], waiting[PACKET:]
            if packet and not waiting:
                far.reset()  # what it said while we were speaking was talked over
                own_end = now
            header = (bytes([0x80, 0]) + (sequence % 2**16).to_bytes(2, "big") + (stamp % 2**32).to_bytes(4, "big")
                      + source)
            send(header + packet.ljust(PACKET, SILENCE))
            sequence, stamp, tick = sequence + 1, stamp + PACKET, tick + 1
            await asyncio.sleep(max(0.0, start + tick * PACKET_SECS - time.monotonic()))
        return "limit"

    def _say(self, line: str, then_beep: bool = False) -> bytes:
        self.said.append(line)
        return to_ulaw(np.concatenate([self._voices[line], beep()]) if then_beep else self._voices[line])

    def _next_line(self) -> bytes:
        script = self._script
        line = script.lines[self.turns - 1] if self.turns <= len(script.lines) else script.then
        return self._say(line) if line else b""
