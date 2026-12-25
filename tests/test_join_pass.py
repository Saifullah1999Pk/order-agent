"""The LiveKit join pass and call reservation (spec 011, contracts/join-pass.md, data-model.md JoinPass and
CallReservation, research R7/R9). Fake LiveKit API and fake clock: no network, no waiting."""

import json
from datetime import datetime
from pathlib import Path

import jwt
import pytest
from livekit import api

from livekit_web_fakes import TEST_KEY, TEST_SECRET, TEST_URL, FakeClock, FakeLiveKitApi, asgi, settle
from order_agent.config import Settings
from order_agent.heads.shared.call_slot import BUSY_TEXT, BusyStartMiddleware, CallSlot
from order_agent.heads.livekit.web import (
    CEILING_SECS,
    FIRST_CHECK_SECS,
    RECHECK_SECS,
    RESERVE_SECS,
    UNAVAILABLE_TEXT,
    JoinApi,
    LiveKitCalls,
)
from order_agent.jobs.registry import JobRegistry

ROOT = Path(__file__).resolve().parent.parent
RESTAURANTS = ROOT / "restaurants"


def _noon() -> datetime:
    return datetime(2026, 12, 9, 12, 0)  # Karachi clock: the files' default deliver_by is not too soon


def _settings(**overrides) -> Settings:
    values = dict(livekit_url=TEST_URL, livekit_api_key=TEST_KEY, livekit_api_secret=TEST_SECRET,
                  internal_token="unit-test-internal")
    values.update(overrides)
    return Settings(**values)


class Rig:
    def __init__(self, settings: Settings | None = None) -> None:
        self.slot = CallSlot()
        self.lk = FakeLiveKitApi()
        self.clock = FakeClock()
        self.registry = JobRegistry(RESTAURANTS)
        settings = settings or _settings()
        self.calls = LiveKitCalls(lambda: settings, self.registry, slot=self.slot, api_factory=self.lk.factory,
                                  clock=_noon, sleep=self.clock.sleep)
        self.join_api = JoinApi(self.calls)

    def request(self, **overrides) -> dict:
        page = self.registry.page_data(_noon())[0]
        choice = page["choices"][0]["id"]
        body = {"job_id": page["job_id"], "choice_id": choice, "fields": dict(page["defaults"][choice])}
        body.update(overrides)
        return body

    async def join(self, body=None, raw: bytes | None = None, chunk: int | None = None):
        data = raw if raw is not None else json.dumps(body if body is not None else self.request()).encode()
        return await asgi(self.join_api, "POST", "/api/livekit/join", data,
                          {"content-type": "application/json"}, chunk=chunk)


async def test_join_returns_pass_and_creates_room_then_dispatch():
    rig = Rig()
    response = await rig.join()
    assert response.status == 200
    data = response.json()
    assert set(data) == {"url", "token", "room", "call_id"}
    assert data["url"] == TEST_URL
    assert data["room"] == "call-" + data["call_id"]
    assert rig.slot.busy

    steps = [entry[0] for entry in rig.lk.log if entry[0] != "open"]
    assert steps == ["create_room", "create_dispatch"]  # contracts/join-pass.md side effects, in order
    room_req = rig.lk.calls("create_room")[0]
    assert (room_req.name, room_req.empty_timeout, room_req.max_participants) == (data["room"], 30, 2)
    dispatch = rig.lk.calls("create_dispatch")[0]
    assert (dispatch.agent_name, dispatch.room) == ("order-agent", data["room"])

    reservation = rig.calls.reservation
    assert (reservation.call_id, reservation.room, reservation.state) == (data["call_id"], data["room"], "reserved")
    assert reservation.job_id == "restaurant_order"
    assert reservation.reserved_at is not None and reservation.started_at is None
    assert response.headers["cache-control"] == "no-store"


async def test_the_dispatch_goes_to_the_agent_named_in_the_settings():
    """Spec 012 FR-014: the test web app dispatches to the test agent only."""
    rig = Rig(_settings(livekit_name="order-agent-test"))
    assert (await rig.join()).status == 200
    assert rig.lk.calls("create_dispatch")[0].agent_name == "order-agent-test"


async def test_token_grants_one_room_ttl_60_and_no_data_publish():
    rig = Rig()
    data = (await rig.join()).json()
    claims = jwt.decode(data["token"], TEST_SECRET, algorithms=["HS256"])
    assert claims["iss"] == TEST_KEY
    assert claims["sub"] == "caller-" + data["call_id"]
    assert claims["name"] == "Caller"
    assert claims["exp"] - claims["nbf"] == 60
    assert claims["video"] == {"roomJoin": True, "room": data["room"], "canPublish": True, "canSubscribe": True,
                               "canPublishData": False}
    assert "roomConfig" not in claims  # no agent dispatch in the token (research R1/R7)
    assert TEST_SECRET not in json.dumps(data)


async def test_busy_when_pipecat_call_active():
    rig = Rig()
    assert rig.slot.try_acquire()  # a Pipecat call holds the shared slot (run_in_slot)
    response = await rig.join()
    assert response.status == 409
    assert response.json() == {"error": "busy", "message": BUSY_TEXT}
    assert rig.lk.log == []  # no room, no dispatch
    assert rig.slot.busy  # still the Pipecat call's


async def test_pipecat_start_busy_when_livekit_reserved():
    rig = Rig()
    assert (await rig.join()).status == 200
    inner_called = []

    async def runner_app(scope, receive, send):
        inner_called.append(scope["path"])

    guard = BusyStartMiddleware(runner_app, slot=rig.slot, restaurants_dir=RESTAURANTS, clock=_noon)
    response = await asgi(guard, "POST", "/start", b"{}")
    assert response.status == 409
    assert response.json()["message"] == BUSY_TEXT
    assert inner_called == []


def test_the_default_slot_is_the_pipecat_one():
    from order_agent.heads.shared.call_slot import CALL_SLOT
    from order_agent.heads.voice.call_slot import CALL_SLOT as VOICE_SLOT

    calls = LiveKitCalls(lambda: _settings(), JobRegistry(RESTAURANTS))
    assert calls.slot is CALL_SLOT is VOICE_SLOT  # FR-008: one slot across both stacks


@pytest.mark.parametrize("raw, words", [
    (b"not json", "JSON"),
    (b"[1, 2]", "job_id"),
    (json.dumps({"choice_id": "x"}).encode(), "job_id"),
    (json.dumps({"job_id": "nope", "choice_id": "x", "fields": {}}).encode(), "unknown job"),
])
async def test_bad_request_messages(raw, words):
    rig = Rig()
    response = await rig.join(raw=raw)
    assert response.status == 400
    data = response.json()
    assert data["error"] == "bad_request" and words in data["message"]
    assert not rig.slot.busy and rig.lk.log == []


async def test_bad_request_messages_for_the_job_fields():
    rig = Rig()
    for body in (
        rig.request(choice_id="no_such_restaurant"),
        rig.request(fields={**rig.request()["fields"], "budget_pkr": "-5"}),
        rig.request(fields={**rig.request()["fields"], "deliver_by": "12:05"}),  # too soon for the restaurant
    ):
        response = await rig.join(body)
        assert response.status == 400, body
        assert response.json()["error"] == "bad_request" and response.json()["message"]
    assert not rig.slot.busy and rig.lk.log == []


async def test_body_over_16k_is_413():
    rig = Rig()
    response = await rig.join(raw=b"{" + b" " * (16 * 1024 + 10) + b"}", chunk=4096)
    assert response.status == 413
    assert response.json() == {"error": "bad_request", "message": "Request too large."}
    assert not rig.slot.busy and rig.lk.log == []


@pytest.mark.parametrize("case", ["unconfigured", "unreachable", "quota", "dispatch_fails"])
async def test_unconfigured_unreachable_or_quota_refused_is_503_and_releases_slot(case):
    rig = Rig(_settings(livekit_api_secret=None) if case == "unconfigured" else None)
    if case == "unreachable":
        rig.lk.fail["create_room"] = OSError("connection refused")
    elif case == "quota":
        rig.lk.fail["create_room"] = api.ServerError(api.ServerErrorCode.RESOURCE_EXHAUSTED, "quota", status=429)
    elif case == "dispatch_fails":
        rig.lk.fail["create_dispatch"] = api.ServerError(api.ServerErrorCode.UNAVAILABLE, "down", status=503)
    response = await rig.join()
    assert response.status == 503
    assert response.json() == {"error": "unavailable", "message": UNAVAILABLE_TEXT}
    assert not rig.slot.busy and rig.calls.reservation is None
    if case == "unconfigured":
        assert rig.lk.log == []
    else:
        assert len(rig.lk.calls("delete_room")) == 1  # any failure in 2-3 deletes the room
        assert rig.lk.closed >= 1
    assert (await rig.join()).status == 503  # nothing left stuck: the same answer again, not 409


async def test_a_failed_room_delete_still_releases_the_slot():
    rig = Rig()
    rig.lk.fail["create_dispatch"] = OSError("down")
    rig.lk.fail["delete_room"] = OSError("down")
    assert (await rig.join()).status == 503
    assert not rig.slot.busy


async def test_reservation_expires_after_20s_and_deletes_room():
    rig = Rig()
    data = (await rig.join()).json()
    assert RESERVE_SECS == 20
    await rig.clock.advance(19.5)
    assert rig.slot.busy and rig.calls.reservation is not None
    await rig.clock.advance(0.5)
    assert not rig.slot.busy and rig.calls.reservation is None
    assert [r.room for r in rig.lk.calls("delete_room")] == [data["room"]]
    assert rig.calls.call_started(data["call_id"], data["room"], "restaurant_order") is False  # too late


async def test_call_start_in_time_stops_the_expiry():
    rig = Rig()
    data = (await rig.join()).json()
    await rig.clock.advance(5)
    assert rig.calls.call_started(data["call_id"], data["room"], "restaurant_order") is True
    reservation = rig.calls.reservation
    assert reservation.state == "active" and reservation.started_at is not None
    await rig.clock.advance(RESERVE_SECS + 5)
    assert rig.slot.busy and rig.lk.calls("delete_room") == []


async def _active(rig: Rig, participants) -> dict:
    data = (await rig.join()).json()
    assert rig.calls.call_started(data["call_id"], data["room"], "restaurant_order")
    rig.lk.participants = participants
    return data


async def test_liveness_first_check_a_minute_after_the_call_starts():
    """Review I2: the room is checked from about 60 s after call-start, then every 60 s."""
    assert (FIRST_CHECK_SECS, RECHECK_SECS) == (60, 60)
    rig = Rig()
    data = await _active(rig, ["caller-x", "agent-y"])
    await rig.clock.advance(59)
    assert rig.lk.calls("list_participants") == []
    await rig.clock.advance(1)
    assert [r.room for r in rig.lk.calls("list_participants")] == [data["room"]]
    await rig.clock.advance(60)
    assert len(rig.lk.calls("list_participants")) == 2 and rig.slot.busy


@pytest.mark.parametrize("participants", [[], ["agent-AJ_1"], ["caller-x"], None],
                         ids=["empty", "agent-alone", "no-agent", "room-gone"])
async def test_two_empty_checks_in_a_row_free_the_slot(participants):
    """No caller, no agent, or no room: the call is over though no call-end came (a crashed agent)."""
    rig = Rig()
    await _active(rig, participants)
    await rig.clock.advance(FIRST_CHECK_SECS)
    assert rig.slot.busy  # one empty answer is not enough (review M2)
    await rig.clock.advance(RECHECK_SECS)
    assert not rig.slot.busy and rig.calls.reservation is None


async def test_a_brief_reconnect_does_not_free_the_slot():
    rig = Rig()
    await _active(rig, ["agent-y"])  # the caller's page is reconnecting
    await rig.clock.advance(FIRST_CHECK_SECS)
    rig.lk.participants = ["caller-x", "agent-y"]  # back
    await rig.clock.advance(RECHECK_SECS)
    rig.lk.participants = ["agent-y"]
    await rig.clock.advance(RECHECK_SECS)
    assert rig.slot.busy  # empty, in use, empty: never two in a row
    await rig.clock.advance(RECHECK_SECS)
    assert not rig.slot.busy


def _record_slot_at_delete(rig: Rig) -> list:
    """Whether the slot was still held each time the room was deleted (the room goes first, then the slot)."""
    seen = []
    delete_room = rig.lk.room.delete_room

    async def recording(req):
        seen.append(rig.slot.busy)
        return await delete_room(req)

    rig.lk.room.delete_room = recording
    return seen


async def test_the_30_minute_ceiling_ends_any_call_room_first():
    """Review I-2: at 30 min after call-start the call ends whatever LiveKit says: the room is deleted (the agent's
    session closes and posts call-end), then the slot is freed."""
    assert CEILING_SECS == 30 * 60
    rig = Rig()
    data = await _active(rig, ["caller-x", "agent-y"])  # LiveKit says the call is still on
    seen = _record_slot_at_delete(rig)
    await rig.clock.advance(CEILING_SECS - 60)
    assert rig.slot.busy and rig.lk.calls("delete_room") == []
    await rig.clock.advance(60)
    assert not rig.slot.busy and rig.calls.reservation is None
    assert [r.room for r in rig.lk.calls("delete_room")] == [data["room"]] and seen == [True]


async def test_livekit_unreachable_keeps_the_slot_until_the_30_minute_ceiling():
    rig = Rig()
    await _active(rig, ["caller-x", "agent-y"])
    rig.lk.fail["list_participants"] = OSError("down")
    await rig.clock.advance(CEILING_SECS - 60)
    assert rig.slot.busy  # unknown is not empty
    await rig.clock.advance(60)
    assert not rig.slot.busy and rig.calls.reservation is None


async def test_two_empty_checks_delete_the_room_before_freeing_the_slot():
    rig = Rig()
    data = await _active(rig, ["agent-y"])
    seen = _record_slot_at_delete(rig)
    await rig.clock.advance(FIRST_CHECK_SECS + RECHECK_SECS)
    assert not rig.slot.busy
    assert [r.room for r in rig.lk.calls("delete_room")] == [data["room"]] and seen == [True]


async def test_a_failed_room_delete_at_the_ceiling_still_frees_the_slot():
    rig = Rig()
    await _active(rig, ["caller-x", "agent-y"])
    rig.lk.fail["delete_room"] = OSError("down")
    await rig.clock.advance(CEILING_SECS)
    assert not rig.slot.busy


async def test_a_call_end_stops_the_checks():
    rig = Rig()
    data = await _active(rig, ["caller-x", "agent-y"])
    assert rig.calls.call_ended(data["call_id"], data["room"])
    await rig.clock.advance(10 * 60)
    assert rig.lk.calls("list_participants") == []


async def test_dispatch_metadata_carries_call_request():
    rig = Rig()
    body = rig.request(fields={**rig.request()["fields"], "avoid": ["  beef "], "budget_pkr": "2500"})
    data = (await rig.join(body)).json()
    metadata = json.loads(rig.lk.calls("create_dispatch")[0].metadata)
    assert set(metadata) == {"call_id", "job_id", "choice_id", "fields"}
    assert metadata["call_id"] == data["call_id"]
    assert metadata["job_id"] == "restaurant_order" and metadata["choice_id"] == body["choice_id"]
    parsed = rig.registry.parse_request(body, _noon())  # the validated request, as the agent will re-read it
    assert metadata["fields"] == parsed.fields
    again = rig.registry.parse_request({k: metadata[k] for k in ("job_id", "choice_id", "fields")}, _noon())
    assert again == parsed


async def test_join_is_post_only():
    rig = Rig()
    response = await asgi(rig.join_api, "GET", "/api/livekit/join")
    assert response.status == 405
    await settle()


@pytest.mark.parametrize("content_type", [None, "text/plain", "application/x-www-form-urlencoded",
                                          "multipart/form-data; boundary=x"])
async def test_join_needs_a_json_content_type(content_type):
    """Review M1: only application/json (which a cross-site page cannot send without a CORS preflight)."""
    rig = Rig()
    headers = {"content-type": content_type} if content_type else {}
    response = await asgi(rig.join_api, "POST", "/api/livekit/join", json.dumps(rig.request()).encode(), headers)
    assert response.status == 415
    assert response.headers["content-type"].startswith("text/plain")
    assert not rig.slot.busy and rig.lk.calls("create_room") == []


async def test_join_takes_json_with_a_charset():
    rig = Rig()
    response = await asgi(rig.join_api, "POST", "/api/livekit/join", json.dumps(rig.request()).encode(),
                          {"content-type": "application/json; charset=utf-8"})
    assert response.status == 200


async def test_two_overlapping_joins_second_gets_409():
    """Review M6: the second request arrives while the first is still creating the room."""
    import asyncio

    rig = Rig()
    gate = asyncio.Event()
    create_room = rig.lk.room.create_room

    async def slow_create_room(req):
        await gate.wait()
        return await create_room(req)

    rig.lk.room.create_room = slow_create_room
    first = asyncio.ensure_future(rig.join())
    await settle()
    assert rig.slot.busy  # taken before LiveKit is asked
    second = await rig.join()
    assert (second.status, second.json()["error"], second.json()["message"]) == (409, "busy", BUSY_TEXT)
    gate.set()
    assert (await first).status == 200
    assert len(rig.lk.calls("create_room")) == 1


async def test_a_call_end_deletes_the_browser_call_room():
    """Found on the server 2026-12-25 (spec 015 browser check): after the agent's goodbye its session closed and
    call-end came, but the room stayed with the caller alone in it, so the page never heard that the call was over
    (LiveKit keeps a room while anyone is in it). Deleting the room disconnects the page."""
    rig = Rig()
    data = await _active(rig, ["caller-x", "agent-y"])
    assert rig.calls.call_ended(data["call_id"], data["room"])
    await settle()
    assert [r.room for r in rig.lk.calls("delete_room")] == [data["room"]]
    assert not rig.slot.busy and rig.calls.reservation is None


async def test_a_late_or_unknown_call_end_deletes_nothing():
    rig = Rig()
    data = await _active(rig, ["caller-x", "agent-y"])
    assert not rig.calls.call_ended("someone-else", data["room"])
    await settle()
    assert rig.lk.calls("delete_room") == [] and rig.slot.busy
