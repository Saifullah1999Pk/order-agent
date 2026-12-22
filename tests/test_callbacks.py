"""The LiveKit agent's call-start / call-end callbacks to the web app (spec 011, contracts/agent-callbacks.md).

Client side: order_agent/heads/livekit/callbacks.py, with an in-memory HTTP fake (no network).
"""

import asyncio

import pytest

from order_agent.heads.livekit.callbacks import (
    CALL_END_PATH,
    CALL_END_RETRIES,
    CALL_START_PATH,
    TIMEOUT_SECS,
    TOKEN_HEADER,
    WebAppCallbacks,
)

BASE = "http://127.0.0.1:7860"
TOKEN = "test-internal-token"


class FakeHttp:
    """Answers each POST with the next scripted status (an exception is raised instead); records every request."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.requests: list[dict] = []

    async def __call__(self, url: str, headers: dict, body: dict, timeout: float) -> int:
        self.requests.append({"url": url, "headers": dict(headers), "body": dict(body), "timeout": timeout})
        answer = self.answers.pop(0) if self.answers else 200
        if isinstance(answer, BaseException):
            raise answer
        if answer == "hang":
            await asyncio.Event().wait()
        return answer


async def _no_sleep(_secs: float) -> None:
    return None


def _client(http: FakeHttp, **kwargs) -> WebAppCallbacks:
    return WebAppCallbacks(BASE, TOKEN, post=http, sleep=_no_sleep, **kwargs)


async def test_call_start_accepts_on_200():
    http = FakeHttp(200)
    assert await _client(http).call_start("c1", "call-c1", "restaurant_order") is True
    assert http.requests == [{
        "url": BASE + CALL_START_PATH,
        "headers": {TOKEN_HEADER: TOKEN},
        "body": {"call_id": "c1", "room": "call-c1", "job_id": "restaurant_order"},
        "timeout": TIMEOUT_SECS,
    }]


@pytest.mark.parametrize("answer", [409, 403, 500, 503, ConnectionRefusedError("down"), OSError("unreachable")])
async def test_call_start_rejects_on_409_or_unreachable_or_5xx(answer):
    http = FakeHttp(answer)
    assert await _client(http).call_start("c1", "call-c1", "restaurant_order") is False
    assert len(http.requests) == 1  # no retries for call-start


@pytest.mark.parametrize("answer, status", [(200, 200), (409, 409), (500, 500), (OSError("unreachable"), None),
                                            ("hang", None)])
async def test_call_start_status_tells_a_clear_refusal_from_no_answer(answer, status):
    """Review I1: the server frees the slot after anything but 200 or a clear 409, so it needs the status."""
    http = FakeHttp(answer)
    assert await _client(http, timeout=0.01).call_start_status("c1", "call-c1", "restaurant_order") == status


async def test_call_end_is_not_retried_on_403():
    """Review M3: a refused token stays refused; retrying only delays the log line."""
    http = FakeHttp(403, 200)
    assert await _client(http).call_end("c1", "call-c1", "no_report", "") is False
    assert len(http.requests) == 1


async def test_call_start_without_a_token_is_refused_without_a_request():
    http = FakeHttp(200)
    assert await WebAppCallbacks(BASE, None, post=http).call_start("c1", "call-c1", "restaurant_order") is False
    assert http.requests == []


async def test_call_end_retries_three_times_then_gives_up():
    http = FakeHttp(*([500] * 10))
    sleeps = []

    async def sleep(secs):
        sleeps.append(secs)

    client = WebAppCallbacks(BASE, TOKEN, post=http, sleep=sleep)
    assert await client.call_end("c1", "call-c1", "ordered", "20261210-150102.json") is False
    assert CALL_END_RETRIES == 3
    assert len(http.requests) == 1 + CALL_END_RETRIES  # the first try, then three retries
    assert len(sleeps) == CALL_END_RETRIES and all(s > 0 for s in sleeps)
    assert http.requests[0]["url"] == BASE + CALL_END_PATH
    assert http.requests[0]["body"] == {"call_id": "c1", "room": "call-c1", "outcome": "ordered",
                                        "report": "20261210-150102.json"}


async def test_call_end_stops_at_the_first_200():
    http = FakeHttp(ConnectionResetError("reset"), 502, 200, 200)
    assert await _client(http).call_end("c1", "call-c1", "no_report", "") is True
    assert len(http.requests) == 3


async def test_token_header_sent():
    http = FakeHttp(200, 200)
    client = _client(http)
    await client.call_start("c1", "call-c1", "restaurant_order")
    await client.call_end("c1", "call-c1", "ordered", "r.json")
    assert [r["headers"] for r in http.requests] == [{TOKEN_HEADER: TOKEN}] * 2
    assert TOKEN_HEADER == "X-Order-Agent-Token"


async def test_timeout_is_3s():
    assert TIMEOUT_SECS == 3.0
    http = FakeHttp("hang")
    client = _client(http, timeout=0.01)  # the same cut-off, shortened so the test is quick
    assert await client.call_start("c1", "call-c1", "restaurant_order") is False
    assert http.requests[0]["timeout"] == 0.01


def test_from_settings_uses_web_url_and_token():
    from order_agent.config import Settings

    client = WebAppCallbacks.from_settings(Settings(internal_token="tok-7f3a", web_url="http://127.0.0.1:9000/"))
    assert client.base_url == "http://127.0.0.1:9000"
    assert "tok-7f3a" not in repr(client)  # the token is never printed


# --- server side: the web app's /internal/livekit/* endpoints (order_agent/heads/livekit/web.py)

import json  # noqa: E402
from datetime import datetime  # noqa: E402
from pathlib import Path  # noqa: E402

from livekit_web_fakes import TEST_KEY, TEST_SECRET, TEST_URL, FakeClock, FakeLiveKitApi, asgi  # noqa: E402
from order_agent.config import Settings  # noqa: E402
from order_agent.heads.livekit.web import (  # noqa: E402
    RESERVE_SECS,
    InternalCallEnd,
    InternalCallStart,
    LiveKitCalls,
)
from order_agent.heads.shared.call_slot import CallSlot  # noqa: E402
from order_agent.jobs.registry import JobRegistry  # noqa: E402

RESTAURANTS = Path(__file__).resolve().parent.parent / "restaurants"
SERVER_TOKEN = "unit-test-internal"


class App:
    """The web app's LiveKit parts with a fake LiveKit API and clock; one call reserved by join()."""

    def __init__(self, token: str | None = SERVER_TOKEN) -> None:
        settings = Settings(livekit_url=TEST_URL, livekit_api_key=TEST_KEY, livekit_api_secret=TEST_SECRET,
                            internal_token=token)
        self.slot = CallSlot()
        self.lk = FakeLiveKitApi()
        self.clock = FakeClock()
        self.registry = JobRegistry(RESTAURANTS)
        self.calls = LiveKitCalls(lambda: settings, self.registry, slot=self.slot, api_factory=self.lk.factory,
                                  clock=lambda: datetime(2026, 12, 9, 12, 0), sleep=self.clock.sleep)
        self.start = InternalCallStart(self.calls)
        self.end = InternalCallEnd(self.calls)

    async def join(self) -> dict:
        page = self.registry.page_data(datetime(2026, 12, 9, 12, 0))[0]
        choice = page["choices"][0]["id"]
        join_pass = await self.calls.join(json.dumps(
            {"job_id": page["job_id"], "choice_id": choice, "fields": page["defaults"][choice]}).encode())
        return {"call_id": join_pass.call_id, "room": join_pass.room, "job_id": page["job_id"]}

    async def post(self, endpoint, body: dict, token: str | None = SERVER_TOKEN, headers: dict | None = None):
        sent = {"content-type": "application/json"}
        if token is not None:
            sent[TOKEN_HEADER] = token
        sent.update(headers or {})
        return await asgi(endpoint, "POST", "/internal/livekit/x", json.dumps(body).encode(), sent)


async def test_internal_call_start_matches_reservation():
    app = await _app_with_call()
    call = app.call
    response = await app.post(app.start, call)
    assert (response.status, response.json()) == (200, {"ok": True})
    assert app.calls.reservation.state == "active" and app.slot.busy


async def _app_with_call() -> App:
    app = App()
    app.call = await app.join()
    return app


async def test_call_start_for_other_or_expired_call_is_409():
    app = await _app_with_call()
    call = app.call
    for other in ({**call, "call_id": "someone-else"}, {**call, "room": "call-other"}, {**call, "job_id": "help_line"},
                  {"call_id": call["call_id"]}, {}):
        response = await app.post(app.start, other)
        assert (response.status, response.json()) == (409, {"error": "not_current"}), other
    assert (await app.post(app.start, call)).status == 200
    assert (await app.post(app.start, call)).status == 409  # a join pass reused: the call is no longer reserved

    expired = await _app_with_call()
    await expired.clock.advance(RESERVE_SECS)
    assert (await expired.post(expired.start, expired.call)).status == 409
    assert not expired.slot.busy


async def test_call_start_with_bad_json_is_409():
    app = await _app_with_call()
    response = await asgi(app.start, "POST", "/internal/livekit/call-start", b"{nope", {TOKEN_HEADER: SERVER_TOKEN})
    assert response.status == 409


async def test_call_end_is_idempotent_and_releases_slot():
    app = await _app_with_call()
    call = app.call
    await app.post(app.start, call)
    end = {"call_id": call["call_id"], "room": call["room"], "outcome": "ordered", "report": "20261210-150102.json"}
    for _ in range(3):
        response = await app.post(app.end, end)
        assert (response.status, response.json()) == (200, {"ok": True})
        assert not app.slot.busy and app.calls.reservation is None
    unknown = await app.post(app.end, {**end, "call_id": "never-seen"})
    assert unknown.status == 200
    bad = await asgi(app.end, "POST", "/internal/livekit/call-end", b"[", {TOKEN_HEADER: SERVER_TOKEN})
    assert bad.status == 200


async def test_call_end_for_another_call_keeps_the_slot():
    app = await _app_with_call()
    await app.post(app.start, app.call)
    await app.post(app.end, {"call_id": "old-call", "room": "call-old-call", "outcome": "ordered", "report": ""})
    assert app.slot.busy and app.calls.reservation is not None


async def test_call_end_while_reserved_releases_slot():
    app = await _app_with_call()  # the agent took the job, then failed before call-start mattered
    await app.post(app.end, {"call_id": app.call["call_id"], "room": app.call["room"], "outcome": "no_report",
                             "report": ""})
    assert not app.slot.busy


@pytest.mark.parametrize("token", [None, "", "wrong", SERVER_TOKEN + "x", SERVER_TOKEN.upper()])
async def test_wrong_token_is_403(token):
    app = await _app_with_call()
    for endpoint in (app.start, app.end):
        response = await app.post(endpoint, app.call, token=token)
        assert response.status == 403
    assert app.calls.reservation.state == "reserved" and app.slot.busy  # nothing changed


async def test_no_configured_token_refuses_every_callback():
    app = App(token=None)
    app.call = await app.join()
    assert (await app.post(app.start, app.call, token="")).status == 403
    assert (await app.post(app.start, app.call, token="None")).status == 403


async def test_forwarded_request_is_403():
    app = await _app_with_call()
    for endpoint in (app.start, app.end):
        response = await app.post(endpoint, app.call, headers={"X-Forwarded-For": "203.0.113.9"})
        assert response.status == 403
    assert app.slot.busy


async def test_internal_routes_are_post_only():
    app = await _app_with_call()
    response = await asgi(app.start, "GET", "/internal/livekit/call-start", b"", {TOKEN_HEADER: SERVER_TOKEN})
    assert response.status == 405


async def test_client_and_server_agree():
    """The agent's client posting straight into the app's endpoints (in memory)."""
    app = await _app_with_call()
    routes = {CALL_START_PATH: app.start, CALL_END_PATH: app.end}

    async def post(url, headers, body, timeout):
        path = url.removeprefix(BASE)
        return (await asgi(routes[path], "POST", path, json.dumps(body).encode(), headers)).status

    client = WebAppCallbacks(BASE, SERVER_TOKEN, post=post, sleep=_no_sleep)
    call = app.call
    assert await client.call_start(call["call_id"], call["room"], call["job_id"]) is True
    assert await client.call_start(call["call_id"], call["room"], call["job_id"]) is False
    assert await client.call_end(call["call_id"], call["room"], "ordered", "r.json") is True
    assert not app.slot.busy


async def test_phone_status_is_posted_once_with_every_value_as_text():
    """Spec 012: the dialler asks again itself before it dials; the app's 409 stops it."""
    posts = []

    async def post(url, headers, body, timeout):
        posts.append((url, body))
        return 409

    callbacks = WebAppCallbacks("http://127.0.0.1:7860", "t", post=post)
    assert await callbacks.phone_status("c-1", "call-c-1", "waiting_retry", attempt=2, result="busy",
                                        detail="sip 486") == 409
    assert posts == [("http://127.0.0.1:7860/internal/livekit/phone-status",
                      {"call_id": "c-1", "room": "call-c-1", "status": "waiting_retry", "attempt": "2",
                       "result": "busy", "detail": "sip 486"})]
