"""The few SIP messages a phone needs to answer and to make a call (RFC 3261), as plain text over UDP. Headers the caller has
to get back are repeated exactly as they came."""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass, field

_SHORT = {"v": "via", "f": "from", "t": "to", "i": "call-id", "m": "contact", "l": "content-length", "c": "content-type"}
_START = re.compile(r"(?P<method>[A-Z]+) sips?:(?P<user>[^@;>\s]+)@\S+ SIP/2\.0")
_NAMES = {"via": "Via", "record-route": "Record-Route", "from": "From", "to": "To", "call-id": "Call-ID", "cseq": "CSeq"}


@dataclass(frozen=True)
class Message:
    method: str  # of a request; "" for a response
    user: str
    status: int  # of a response; 0 for a request
    fields: tuple[tuple[str, str], ...]  # lower-case long name, value
    body: str

    def headers(self, name: str) -> list[str]:
        return [value for key, value in self.fields if key == name]

    def header(self, name: str) -> str:
        return next(iter(self.headers(name)), "")

    @property
    def cseq(self) -> int:
        return int(self.header("cseq").split()[0])


def parse(data: bytes) -> Message | None:
    """A request or response with the headers every message must have; None for anything else that arrives."""
    try:
        head, _, body = data.decode("utf-8").partition("\r\n\r\n")
    except UnicodeDecodeError:
        return None
    first, *lines = head.split("\r\n")
    fields = []
    for line in lines:
        name, colon, value = line.partition(":")
        if colon:
            name = name.strip().lower()
            fields.append((_SHORT.get(name, name), value.strip()))
    request = _START.fullmatch(first)
    response_line = re.match(r"SIP/2\.0 (\d{3})\b", first)
    if request is None and response_line is None:
        return None
    message = Message(request["method"] if request else "", request["user"] if request else "",
                      int(response_line[1]) if response_line else 0, tuple(fields), body)
    complete = all(message.header(name) for name in ("via", "from", "to", "call-id"))
    return message if complete and re.match(r"[0-9]+ [A-Z]+$", message.header("cseq")) else None


def response(request: Message, code: int, reason: str, *, tag: str, contact: str, sdp: str = "") -> bytes:
    lines = [f"SIP/2.0 {code} {reason}"]
    lines += [f"{_NAMES[name]}: {value}" for name, value in request.fields if name in ("via", "record-route")]
    for name in ("from", "to", "call-id", "cseq"):
        value = request.header(name)
        if name == "to" and code != 100 and ";tag=" not in value:
            value += f";tag={tag}"
        lines.append(f"{_NAMES[name]}: {value}")
    lines.append(f"Contact: <{contact}>")
    return _finish(lines, sdp)


def bye(invite: Message, *, tag: str, via: str) -> bytes:
    """Our hang-up of the call this INVITE started: the two ends change places, and it takes the recorded route."""
    target = re.search(r"<([^>]+)>", invite.header("contact"))
    lines = [f"BYE {target[1] if target else invite.header('contact')} SIP/2.0",
             f"Via: SIP/2.0/UDP {via};branch={_new_branch()};rport", "Max-Forwards: 70"]
    lines += [f"Route: {route}" for route in invite.headers("record-route")]
    lines += [f"From: {invite.header('to')};tag={tag}", f"To: {invite.header('from')}",
              f"Call-ID: {invite.header('call-id')}", "CSeq: 1 BYE"]
    return _finish(lines, "")


def digest_answer(challenge: str, *, method: str, uri: str, user: str, password: str, cnonce: str = "") -> str:
    """The value of an Authorization header for this challenge (RFC 2617, MD5)."""

    def md5(text: str) -> str:
        return hashlib.md5(text.encode("utf-8")).hexdigest()

    asked = {name.lower(): quoted or plain for name, quoted, plain in
             re.findall(r'(\w+)=(?:"([^"]*)"|([^\s,"]+))', challenge)}
    realm, nonce = asked.get("realm", ""), asked.get("nonce", "")
    secret, request = md5(f"{user}:{realm}:{password}"), md5(f"{method}:{uri}")
    fields = [f'username="{user}"', f'realm="{realm}"', f'nonce="{nonce}"', f'uri="{uri}"']
    if "auth" in asked.get("qop", "").split(","):
        cnonce = cnonce or secrets.token_hex(8)
        proof = md5(f"{secret}:{nonce}:00000001:{cnonce}:auth:{request}")
        fields += ["qop=auth", "nc=00000001", f'cnonce="{cnonce}"']
    else:
        proof = md5(f"{secret}:{nonce}:{request}")
    fields += [f'response="{proof}"', "algorithm=MD5"]
    if "opaque" in asked:
        fields.append(f'opaque="{asked["opaque"]}"')
    return "Digest " + ", ".join(fields)


@dataclass
class Dialog:
    """The requests of one call that we make to ``uri``."""

    uri: str
    host: str  # our public address
    port: int
    call_id: str = field(default_factory=lambda: secrets.token_hex(12))
    tag: str = field(default_factory=lambda: secrets.token_hex(6))
    cseq: int = 0
    _branch: str = ""  # of the last INVITE
    _to: str = ""  # with the far end's tag once it has answered
    _target: str = ""
    _routes: tuple[str, ...] = ()

    @property
    def contact(self) -> str:
        return f"sip:robot-caller@{self.host}:{self.port}"

    def invite(self, sdp: str, login: str = "") -> bytes:
        """``login``: a whole Authorization header. The Call-ID stays: the far end's nonce belongs to it."""
        self.cseq += 1
        self._branch = _new_branch()
        lines = self._request("INVITE", self.uri, self.cseq, self._branch, f"<{self.uri}>")
        return _finish([*lines, f"Contact: <{self.contact}>", *([login] if login else [])], sdp)

    def cancel(self) -> bytes:
        return _finish(self._request("CANCEL", self.uri, self.cseq, self._branch, f"<{self.uri}>"), "")

    def answered(self, answer: Message) -> None:
        """The far end picked up: later requests go to its contact, along the recorded route (last recorded first)."""
        contact = re.search(r"<([^>]+)>", answer.header("contact"))
        self._to, self._target = answer.header("to"), contact[1] if contact else self.uri
        routes = [one.strip() for line in answer.headers("record-route") for one in re.split(r",(?=\s*<)", line)]
        self._routes = tuple(reversed(routes))

    def ack(self, answer: Message) -> bytes:
        if answer.status == 200:
            return _finish(self._request("ACK", self._target, self.cseq, _new_branch(), self._to, self._routes), "")
        return _finish(self._request("ACK", self.uri, self.cseq, self._branch, answer.header("to")), "")

    def bye(self) -> bytes:
        return _finish(self._request("BYE", self._target, self.cseq + 1, _new_branch(), self._to, self._routes), "")

    def _request(self, method: str, target: str, cseq: int, branch: str, to: str, routes: tuple[str, ...] = ()) -> list[str]:
        return [f"{method} {target} SIP/2.0", f"Via: SIP/2.0/UDP {self.host}:{self.port};branch={branch};rport",
                "Max-Forwards: 70", *(f"Route: {route}" for route in routes),
                f"From: <sip:robot-caller@{self.host}>;tag={self.tag}", f"To: {to}", f"Call-ID: {self.call_id}",
                f"CSeq: {cseq} {method}"]


def _new_branch() -> str:
    return f"z9hG4bK{secrets.token_hex(8)}"


def _finish(lines: list[str], sdp: str) -> bytes:
    if sdp:
        lines.append("Content-Type: application/sdp")
    return "\r\n".join([*lines, f"Content-Length: {len(sdp)}", "", sdp]).encode("utf-8")


def route_address(invite: Message) -> tuple[str, int] | None:
    """Where the first recorded route says the call's messages go."""
    found = re.search(r"sips?:(?:[^@>;]+@)?([^:;>]+)(?::(\d+))?", invite.header("record-route"))
    return (found[1], int(found[2] or 5060)) if found else None


def media_address(sdp: str) -> tuple[str, int] | None:
    """Where the caller wants its sound; None when it does not offer PCMU (payload type 0)."""
    media = re.search(r"(?m)^m=audio (\d+) \S+ ([\d ]+)", sdp)
    if media is None or "0" not in media[2].split():
        return None
    address = r"(?m)^c=IN IP4 ([\d.]+)"
    own = re.search(address, sdp[media.start():]) or re.search(address, sdp)
    return (own[1], int(media[1])) if own else None


def sdp_answer(public_ip: str, media_port: int) -> str:
    return "\r\n".join([
        "v=0", f"o=- 1 1 IN IP4 {public_ip}", "s=robot phone", f"c=IN IP4 {public_ip}", "t=0 0",
        f"m=audio {media_port} RTP/AVP 0 101", "a=rtpmap:0 PCMU/8000", "a=rtpmap:101 telephone-event/8000",
        "a=fmtp:101 0-15", "a=ptime:20", "a=sendrecv", ""])
