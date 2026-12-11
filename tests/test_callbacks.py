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
