"""A small SIP line on 127.0.0.1 for the robot caller's tests (spec 012 T023): it behaves as LiveKit's does (407 with a
nonce, Record-Route, 486 or an answer) and can speak and hang up. Real UDP sockets, this machine only."""

import asyncio
import hashlib
import re

import numpy as np

from order_agent.evaltools.robot_phone.audio import to_ulaw
from sip_caller import _Socket

USER, PASSWORD, NUMBER = "caller", "correct-horse-battery", "helpline"


def _md5(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


def header(message: str, name: str) -> str:
    found = re.search(rf"(?im)^{name}: *(.*?)\r?$", message)
    return found[1] if found else ""


class SipLine:
    """``qop``: whether the login asks for it. ``lose``: how many first INVITEs get lost on the way."""

    def __init__(self, *, qop: bool = True, lose: int = 0, rings_only: bool = False) -> None:
        self.qop, self.lose, self.rings_only = qop, lose, rings_only
        self.requests: list[str] = []
        self.busy = False  # a call is going on
        self.heard_packets = 0
        self.call: dict | None = None
        self.media = None

    async def __aenter__(self):
        loop = asyncio.get_running_loop()
        self.sip, _ = await loop.create_datagram_endpoint(lambda: _Socket(self._sip), local_addr=("127.0.0.1", 0))
        self.rtp, _ = await loop.create_datagram_endpoint(lambda: _Socket(self._rtp), local_addr=("127.0.0.1", 0))
        self.port = self.sip.get_extra_info("sockname")[1]
        self.rtp_port = self.rtp.get_extra_info("sockname")[1]
        self.domain = f"127.0.0.1:{self.port}"
        return self

    async def __aexit__(self, *_exc) -> None:
        self.sip.close()
        self.rtp.close()

    def _rtp(self, _data, _addr) -> None:
        self.heard_packets += 1

    def methods(self) -> list[str]:
        return [r.split()[0] for r in self.requests]

    def _answer(self, request: str, addr, status: str, *extra: str, body: str = "") -> None:
        to = header(request, "To")
        lines = [f"SIP/2.0 {status}", f"Via: {header(request, 'Via')}", "Record-Route: <sip:127.0.0.1;lr>",
                 f"Record-Route: <sip:127.0.0.1:{self.port};lr>", f"From: {header(request, 'From')}",
                 f"To: {to}" + ("" if "tag=" in to else ";tag=line"), f"Call-ID: {header(request, 'Call-ID')}",
                 f"CSeq: {header(request, 'CSeq')}", f"Contact: <sip:livekit@127.0.0.1:{self.port}>", *extra]
        self.sip.sendto("\r\n".join([*lines, f"Content-Length: {len(body)}", "", body]).encode(), addr)

    def _login_ok(self, request: str) -> bool:
        given = dict(re.findall(r'(\w+)="?([^",]+)"?', header(request, "Proxy-Authorization")))
        a1, a2 = _md5(f"{USER}:livekit:{PASSWORD}"), _md5(f"INVITE:{given['uri']}")
        middle = f"n0nce:{given['nc']}:{given['cnonce']}:auth" if self.qop else "n0nce"
        return given["username"] == USER and given["response"] == _md5(f"{a1}:{middle}:{a2}")

    def _sip(self, data, addr) -> None:
        request = data.decode()
        self.requests.append(request)
        method = request.split()[0]
        if method in ("ACK", "SIP/2.0"):
            return
        if method in ("BYE", "CANCEL"):
            self.busy = False
            self._answer(request, addr, "200 OK")
            if method == "CANCEL":
                self._answer(self.call["invite"], addr, "487 Request Terminated")
            return
        if self.lose:
            self.lose -= 1
            return
        if not header(request, "Proxy-Authorization"):
            self._answer(request, addr, "407 Unauthorized", 'Proxy-Authenticate: Digest realm="livekit", nonce="n0nce", '
                         'algorithm=MD5' + (', qop="auth"' if self.qop else ""))
        elif not self._login_ok(request):
            self._answer(request, addr, "401 Unauthorized")
        elif self.busy:
            self._answer(request, addr, "180 Ringing")
            self._answer(request, addr, "486 Busy Here")
        else:
            self.busy, self.call = True, {"invite": request, "addr": addr}
            self._answer(request, addr, "100 Trying")
            self._answer(request, addr, "180 Ringing")
            if not self.rings_only:
                self.media = (re.search(r"c=IN IP4 (\S+)", request)[1], int(re.search(r"m=audio (\d+)", request)[1]))
                self._answer(request, addr, "200 OK", "Content-Type: application/sdp", body=(
                    f"v=0\r\nc=IN IP4 127.0.0.1\r\nm=audio {self.rtp_port} RTP/AVP 0 101\r\n"))

    async def speak(self, secs: float) -> None:
        tone = to_ulaw((8000 * np.sin(np.arange(160) / 3)).astype(np.int16))
        for number in range(int(secs / 0.02)):
            self.rtp.sendto(bytes([0x80, 0]) + number.to_bytes(2, "big") + bytes(8) + tone, self.media)
            await asyncio.sleep(0.02)

    def hang_up(self) -> None:
        invite, addr = self.call["invite"], self.call["addr"]
        self.busy = False
        self.sip.sendto("\r\n".join([
            f"BYE sip:x@{addr[0]}:{addr[1]} SIP/2.0", f"Via: SIP/2.0/UDP 127.0.0.1:{self.port};branch=z9hG4bKbye",
            f"From: {header(invite, 'To')};tag=line", f"To: {header(invite, 'From')}",
            f"Call-ID: {header(invite, 'Call-ID')}", "CSeq: 1 BYE", "Content-Length: 0", "", ""]).encode(), addr)

    async def until(self, condition, timeout: float = 5.0) -> None:
        async with asyncio.timeout(timeout):
            while not condition():
                await asyncio.sleep(0.01)
