"""What became of one dialling of a phone (spec 012 FR-004, FR-005; LiveKit's errors were measured in research R2)."""

from __future__ import annotations

import traceback
from pathlib import Path

from livekit import api

ANSWERED, BUSY, NO_ANSWER, DECLINED, VOICEMAIL, FAULT = (
    "answered", "busy", "no_answer", "declined", "voicemail", "fault")
ATTEMPT_RESULTS = (ANSWERED, BUSY, NO_ANSWER, DECLINED, VOICEMAIL, FAULT)
CANCELLED = "cancelled"  # a result of the whole call only: the tester stopped it
INCOMING, OUTGOING = "incoming", "outgoing"  # the directions of a call
CALL_RESULTS = (*ATTEMPT_RESULTS, CANCELLED)

# 600 is "busy everywhere". 487 is the phone's answer to our own CANCEL, sent when the ringing time is over.
_BY_SIP_CODE = {486: BUSY, 600: BUSY, 603: DECLINED, 480: NO_ANSWER, 408: NO_ANSWER, 487: NO_ANSWER}
_RANG_OUT = (api.ServerErrorCode.CANCELED, api.ServerErrorCode.DEADLINE_EXCEEDED)


def _sip_code(error: BaseException) -> int | None:
    return error.sip_status_code if isinstance(error, api.SipCallError) else None


def result_of(error: BaseException) -> str:
    """The result of an attempt that LiveKit ended with this error. A phone that is not there looks like no answer."""
    code = _sip_code(error)
    if code is not None:
        return _BY_SIP_CODE.get(code, FAULT)
    if isinstance(error, api.ServerError) and error.code in _RANG_OUT:
        return NO_ANSWER
    return FAULT


def retried(result: str) -> bool:
    return result in (BUSY, NO_ANSWER)


def fault_text(error: BaseException) -> str:
    """What went wrong and where, for the log: without the message and without loguru's values of variables, since both
    may hold an address."""
    frames = traceback.extract_tb(error.__traceback__)
    at = f" at {Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else ""
    return f"{type(error).__name__}{at}"


def failure_detail(error: BaseException) -> str:
    """The error for logs and records: a code only, since LiveKit's own message may hold the address."""
    code = _sip_code(error)
    if code is not None:
        return f"sip {code}"
    return error.code if isinstance(error, api.ServerError) else type(error).__name__
