"""LiveKit's dialling errors as attempt results, and which results are tried again (spec 012 FR-004, FR-005,
research R2)."""

import asyncio

import pytest
from livekit import api
from livekit.api.twirp_client import SipCallError

from order_agent.heads.livekit.phone.results import ATTEMPT_RESULTS, failure_detail, retried, result_of


def _sip(code) -> SipCallError:
    return SipCallError("unavailable", "sip:robot@203.0.113.5 said no", status=503,
                        metadata={"sip_status_code": str(code), "sip_status": "Nope"})


@pytest.mark.parametrize("error, result", [
    (_sip(486), "busy"), (_sip(600), "busy"),
    (_sip(603), "declined"),
    (_sip(480), "no_answer"), (_sip(408), "no_answer"), (_sip(487), "no_answer"),
    (_sip(404), "fault"), (_sip(403), "fault"), (_sip(500), "fault"), (_sip(503), "fault"), (_sip("junk"), "fault"),
    (api.ServerError("canceled", "ringing timeout", status=408), "no_answer"),
    (api.ServerError("deadline_exceeded", "", status=408), "no_answer"),
    (api.ServerError("resource_exhausted", "minutes used up", status=429), "fault"),
    (api.ServerError("unauthenticated", "", status=401), "fault"),
    (OSError("no network"), "fault"),
    (asyncio.TimeoutError(), "fault"),  # LiveKit itself did not answer; the phone's own silence is a 408
])
def test_every_error_has_one_result(error, result):
    assert result_of(error) == result
    assert result in ATTEMPT_RESULTS


def test_only_busy_and_no_answer_are_tried_again():
    assert {r for r in ATTEMPT_RESULTS if retried(r)} == {"busy", "no_answer"}
    assert set(ATTEMPT_RESULTS) == {"answered", "busy", "no_answer", "declined", "voicemail", "fault"}


def test_the_detail_for_logs_never_holds_an_address():
    assert failure_detail(_sip(486)) == "sip 486"
    assert failure_detail(api.ServerError("resource_exhausted", "x", status=429)) == "resource_exhausted"
    assert failure_detail(OSError("203.0.113.5 unreachable")) == "OSError"
