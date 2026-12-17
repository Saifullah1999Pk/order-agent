"""Dialling a saved phone: attempts, waits, status posts and cancelling (spec 012 US2, FR-003 to FR-005).
A fake LiveKit call, a fake clock: nothing is dialled."""

import asyncio

import pytest
from livekit import api

from livekit_web_fakes import FakeClock, settle
from order_agent.config import Settings
from order_agent.heads.livekit.phone.dialer import MAX_CALL_SECS, PHONE_IDENTITY, Dialer, dial_request
from order_agent.heads.livekit.phone.phones import SavedPhone

BUSY = api.SipCallError("unavailable", "busy", status=503, metadata={"sip_status_code": "486"})
DECLINED = api.SipCallError("unavailable", "no", status=503, metadata={"sip_status_code": "603"})
NO_ANSWER = api.ServerError("canceled", "ringing timeout", status=408)


class Rig:
    """outcomes: what each dialling does: None answers, an exception fails, an Event waits for it and then answers."""

    def __init__(self, *outcomes, attempts=3, post_status=200) -> None:
        self.outcomes = list(outcomes)
        self.clock = FakeClock()
        self.dialled = 0
        self.hung = 0  # diallings stopped while they rang
        self.posts: list[tuple] = []
        self.post_status = post_status  # a status, or {status name: [answers...]}
        self.dialer = Dialer(self.dial, self.post, attempts=attempts, retry_secs=30, sleep=self.clock.sleep)

    async def dial(self) -> None:
        self.dialled += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, asyncio.Event):
            try:
                await outcome.wait()
            except asyncio.CancelledError:
                self.hung += 1
                raise
        elif outcome is not None:
            raise outcome

    async def post(self, status, *, attempt=0, result="", detail=""):
        self.posts.append((status, attempt, result))
        if isinstance(self.post_status, dict):
            answers = self.post_status.get(status)
            return answers.pop(0) if answers else 200
        return self.post_status


async def test_answered_at_once():
    rig = Rig(None)
    assert await rig.dialer.run() == "answered"
    assert rig.posts == [("dialling", 1, ""), ("answered", 1, "")]


async def test_busy_is_tried_again_after_the_wait_up_to_three_attempts():
    rig = Rig(BUSY, NO_ANSWER, BUSY)
    run = asyncio.ensure_future(rig.dialer.run())
    await rig.clock.advance(29)
    assert rig.dialled == 1  # still waiting
    await rig.clock.advance(1)
    assert rig.dialled == 2
    await rig.clock.advance(30)
    assert await run == "busy" and rig.dialled == 3
    assert rig.posts == [
        ("dialling", 1, ""), ("waiting_retry", 1, "busy"), ("dialling", 2, ""), ("waiting_retry", 2, "no_answer"),
        ("dialling", 3, ""), ("finished", 3, "busy")]


async def test_busy_once_then_answered():
    rig = Rig(BUSY, None)
    run = asyncio.ensure_future(rig.dialer.run())
    await rig.clock.advance(30)
    assert await run == "answered"
    assert rig.posts[-2:] == [("dialling", 2, ""), ("answered", 2, "")]


@pytest.mark.parametrize("error, result", [(DECLINED, "declined"), (OSError("down"), "fault"),
                                           (api.ServerError("resource_exhausted", "", status=429), "fault")])
async def test_declined_and_faults_are_not_tried_again(error, result):
    rig = Rig(error)
    assert await rig.dialer.run() == result
    assert rig.dialled == 1 and rig.posts[-1] == ("finished", 1, result)


async def test_the_number_of_attempts_is_a_setting():
    rig = Rig(BUSY, attempts=1)
    assert await rig.dialer.run() == "busy" and rig.dialled == 1


async def test_cancel_during_a_wait_makes_no_further_call():
    rig = Rig(BUSY, None)
    run = asyncio.ensure_future(rig.dialer.run())
    await rig.clock.advance(10)
    rig.dialer.cancel()
    assert await run == "cancelled"
    await rig.clock.advance(60)
    assert rig.dialled == 1


async def test_cancel_while_ringing_stops_the_dialling():
    rig = Rig(asyncio.Event())
    run = asyncio.ensure_future(rig.dialer.run())
    await settle()
    rig.dialer.cancel()
    assert await run == "cancelled" and rig.hung == 1


async def test_cancel_beats_an_answer_at_the_same_moment():
    answered = asyncio.Event()
    rig = Rig(answered)
    run = asyncio.ensure_future(rig.dialer.run())
    await settle()
    answered.set()
    rig.dialer.cancel()
    assert await run == "cancelled"


async def test_cancelled_before_it_starts_dials_nothing():
    rig = Rig(None)
    rig.dialer.cancel()
    assert await rig.dialer.run() == "cancelled" and rig.dialled == 0


async def test_the_web_app_saying_it_is_not_the_current_call_stops_everything():
    """The tester's Cancel reaches the web app first: the next status post is refused and nothing more is dialled."""
    rig = Rig(BUSY, None, post_status={"dialling": [200, 409]})
    run = asyncio.ensure_future(rig.dialer.run())
    await rig.clock.advance(30)
    assert await run == "cancelled" and rig.dialled == 1


async def test_no_phone_is_dialled_unless_the_web_app_took_the_post():
    """Unreachable (None): tried again twice, then a fault: never a phone ringing that nobody can stop."""
    rig = Rig(None, post_status={"dialling": [None, None, None]})
    run = asyncio.ensure_future(rig.dialer.run())
    await rig.clock.advance(5)
    assert await run == "fault" and rig.dialled == 0
    rig = Rig(None, post_status={"dialling": [None, 200]})
    run = asyncio.ensure_future(rig.dialer.run())
    await rig.clock.advance(5)
    assert await run == "answered"


async def test_ringing_is_posted_once_per_attempt_and_only_while_dialling():
    answered = asyncio.Event()
    rig = Rig(answered)
    run = asyncio.ensure_future(rig.dialer.run())
    await settle()
    rig.dialer.ringing()
    rig.dialer.ringing()
    await settle()
    answered.set()
    assert await run == "answered"
    rig.dialer.ringing()
    await settle()
    assert rig.posts == [("dialling", 1, ""), ("ringing", 1, ""), ("answered", 1, "")]


async def test_a_refused_ringing_post_stops_the_call_too():
    """Review M8: a 409 counts at any time."""
    rig = Rig(asyncio.Event(), post_status={"ringing": [409]})
    run = asyncio.ensure_future(rig.dialer.run())
    await settle()
    rig.dialer.ringing()
    assert await run == "cancelled" and rig.hung == 1


async def test_stopping_the_job_stops_the_dialling():
    rig = Rig(asyncio.Event())
    run = asyncio.ensure_future(rig.dialer.run())
    await settle()
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    await settle()
    assert rig.hung == 1


# --- the request to LiveKit


def _settings(**values) -> Settings:
    return Settings(**values)


def test_a_sip_address_is_dialled_directly_without_the_trunk_login():
    phone = SavedPhone("robot", "Test restaurant", "restaurant", "sip", "robot", "203.0.113.5:5070")
    req = dial_request(_settings(sip_host="sip.example.com", sip_user="me", sip_password="secret", phone_ring_secs=12),
                       phone, "call-1")
    assert (req.trunk.hostname, req.trunk.transport) == ("203.0.113.5:5070", api.SIP_TRANSPORT_UDP)
    assert (req.trunk.auth_username, req.trunk.auth_password) == ("", "")  # never sent to another host
    assert (req.sip_call_to, req.room_name, req.participant_identity) == ("robot", "call-1", PHONE_IDENTITY)
    assert req.participant_name == "Test restaurant" and req.hide_phone_number
    assert req.wait_until_answered and req.ringing_timeout.seconds == 12
    assert req.max_call_duration.seconds == MAX_CALL_SECS == 30 * 60
    assert req.sip_number == "orderagent"  # the name LiveKit took in the test of research R2


def test_a_number_goes_through_the_phone_company_in_the_settings():
    phone = SavedPhone("desk", "Desk", "restaurant", "tel", "+15550100123")
    req = dial_request(_settings(sip_host="sip.example.com", sip_user="me", sip_password="secret", sip_from="+15550100"),
                       phone, "call-1")
    assert (req.trunk.hostname, req.trunk.auth_username, req.trunk.auth_password) == ("sip.example.com", "me", "secret")
    assert (req.sip_call_to, req.sip_number) == ("+15550100123", "+15550100")
    with pytest.raises(ValueError):
        dial_request(_settings(), phone, "call-1")  # no phone company set up


@pytest.mark.parametrize(("setting", "expected"), [
    (None, api.SIP_MEDIA_ENCRYPT_ALLOW),  # default: a phone app that insists on SRTP answers (Linphone's 488)
    ("off", api.SIP_MEDIA_ENCRYPT_DISABLE),
    ("require", api.SIP_MEDIA_ENCRYPT_REQUIRE),
])
def test_the_call_offers_encrypted_audio_as_the_settings_say(setting, expected):
    phone = SavedPhone("app", "Phone app", "restaurant", "sip", "me", "sip.example.com")
    settings = _settings() if setting is None else _settings(sip_encryption=setting)
    assert dial_request(settings, phone, "call-1").media_encryption == expected
