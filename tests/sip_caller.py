"""A small SIP caller on 127.0.0.1 for the robot phone's tests (spec 012 T012): it dials as LiveKit does (Record-Route,
G722 offered first) and can speak, listen, cancel and hang up. Real UDP sockets, this machine only."""

import asyncio
import re

import numpy as np

from order_agent.evaltools.robot_phone.audio import from_ulaw, to_ulaw


class _Socket(asyncio.DatagramProtocol):
    def __init__(self, on_data) -> None:
        self._on_data = on_data

    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data, addr) -> None:
        self._on_data(data, addr)


class SipCaller:
    def __init__(self, robot_port: int, user: str = "robot-order-karahi", *, call_id: str = "call-1",
                 ack: bool = True, codecs: str = "9 0 8 101") -> None:
        self.robot = ("127.0.0.1", robot_port)
        self.user, self.call_id, self.ack, self.codecs = user, call_id, ack, codecs
        self.responses: list[str] = []
        self.requests: list[str] = []  # what the robot sent as a request: BYE
        self.heard = np.zeros(0, np.int16)
        self.packets: list[bytes] = []
        self.to = f"<sip:{user}@127.0.0.1>"
        self.media = None
        self._news = asyncio.Event()

    async def __aenter__(self):
        loop = asyncio.get_running_loop()
        self.sip, _ = await loop.create_datagram_endpoint(lambda: _Socket(self._sip), local_addr=("127.0.0.1", 0))
        self.rtp, _ = await loop.create_datagram_endpoint(lambda: _Socket(self._rtp), local_addr=("127.0.0.1", 0))
        self.port = self.sip.get_extra_info("sockname")[1]
        self.rtp_port = self.rtp.get_extra_info("sockname")[1]
        return self

    async def __aexit__(self, *_exc) -> None:
        self.sip.close()
        self.rtp.close()

    def _rtp(self, data, _addr) -> None:
        self.packets.append(data)
        self.heard = np.concatenate([self.heard, from_ulaw(data[12:])])

    def _sip(self, data, _addr) -> None:
        text = data.decode()
        if text.startswith("SIP/2.0"):
            self.responses.append(text)
            code = self.codes()[-1]
            if code >= 200 and "INVITE" in re.search(r"CSeq:.*", text)[0]:
                self.to = re.search(r"(?m)^To: (.*)\r$", text)[1]
                if code == 200:
                    self.media = ("127.0.0.1", int(re.search(r"m=audio (\d+)", text)[1]))
                if self.ack:
                    self.send("ACK", cseq=1)
        else:
            self.requests.append(text)
            lines = [line for line in text.split("\r\n") if re.match(r"(?i)(via|from|to|call-id|cseq):", line)]
            self.sip.sendto("\r\n".join(["SIP/2.0 200 OK", *lines, "Content-Length: 0", "", ""]).encode(), self.robot)
        self._news.set()

    def codes(self) -> list[int]:
        return [int(r.split()[1]) for r in self.responses]

    def send(self, method: str, cseq: int = 2, body: str = "") -> None:
        lines = [
            f"{method} sip:{self.user}@127.0.0.1:{self.robot[1]} SIP/2.0",
            f"Via: SIP/2.0/UDP 127.0.0.1:{self.port};branch=z9hG4bK{method}{cseq};rport",
            "Via: SIP/2.0/UDP 203.0.113.7;branch=z9hG4bKinner",
            f"Record-Route: <sip:127.0.0.1:{self.port};lr>",
            "Record-Route: <sip:203.0.113.7;lr>",
            "Max-Forwards: 70",
            "From: <sip:order-agent@203.0.113.7>;tag=caller",
            f"To: {self.to}",
            f"Call-ID: {self.call_id}",
            f"CSeq: {cseq} {method}",
            f"Contact: <sip:livekit@127.0.0.1:{self.port}>",
        ]
        if body:
            lines.append("Content-Type: application/sdp")
        self.sip.sendto("\r\n".join([*lines, f"Content-Length: {len(body)}", "", body]).encode(), self.robot)

    def invite(self) -> None:
        self.send("INVITE", cseq=1, body=(
            "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=LiveKit\r\nc=IN IP4 127.0.0.1\r\nt=0 0\r\n"
            f"m=audio {self.rtp_port} RTP/AVP {self.codecs}\r\na=rtpmap:9 G722/8000\r\na=rtpmap:0 PCMU/8000\r\n"
            "a=rtpmap:101 telephone-event/8000\r\na=sendrecv\r\n"))

    async def until(self, condition, timeout: float = 5.0) -> None:
        async with asyncio.timeout(timeout):
            while not condition():
                self._news.clear()
                try:
                    await asyncio.wait_for(self._news.wait(), 0.02)
                except TimeoutError:
                    pass

    async def final(self) -> int:
        await self.until(lambda: self.codes() and self.codes()[-1] >= 200)
        return self.codes()[-1]

    async def speak(self, secs: float) -> None:
        """A loud tone, in 20 ms packets in real time."""
        tone = to_ulaw((8000 * np.sin(np.arange(160) / 3)).astype(np.int16))
        for number in range(int(secs / 0.02)):
            self.rtp.sendto(bytes([0x80, 0]) + number.to_bytes(2, "big") + bytes(8) + tone, self.media)
            await asyncio.sleep(0.02)

    def loud_secs(self) -> float:
        """How much of what came from the robot was not silence."""
        return float(np.count_nonzero(np.abs(self.heard.astype(np.int32)) > 500)) / 8000
