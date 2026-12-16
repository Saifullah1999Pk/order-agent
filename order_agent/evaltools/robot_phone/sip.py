"""The few SIP messages an answering phone needs (RFC 3261), as plain text over UDP. Headers the caller has to get back
are repeated exactly as they came."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass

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
             f"Via: SIP/2.0/UDP {via};branch=z9hG4bK{secrets.token_hex(8)};rport", "Max-Forwards: 70"]
    lines += [f"Route: {route}" for route in invite.headers("record-route")]
    lines += [f"From: {invite.header('to')};tag={tag}", f"To: {invite.header('from')}",
              f"Call-ID: {invite.header('call-id')}", "CSeq: 1 BYE"]
    return _finish(lines, "")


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
