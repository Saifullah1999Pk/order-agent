"""Phone calls on the web app (spec 012 T006, T007): the request, the watcher's pass, status, cancelling, records and
the safety checks. Fake LiveKit API and clock: no network, nothing dialled."""

import asyncio
import json
import time
from datetime import datetime
from pathlib import Path

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from livekit import api

from livekit_web_fakes import TEST_KEY, TEST_SECRET, TEST_URL, FakeClock, FakeLiveKitApi, asgi, settle
from order_agent.config import Settings
from order_agent.heads.livekit.phone.phones import SavedPhone
from order_agent.heads.livekit.phone.records import PhoneRecords
from order_agent.heads.livekit.web import (
    CEILING_SECS,
    FIRST_CHECK_SECS,
    RECHECK_SECS,
    RESERVE_SECS,
    ROOM_GONE_SECS,
    UNAVAILABLE_TEXT,
    InternalCallEnd,
    InternalPhoneStatus,
    JobsApi,
    JoinApi,
    LiveKitCalls,
    PhoneCallApi,
    PhoneCallItemApi,
    register_livekit,
)
from order_agent.heads.shared.call_slot import BUSY_TEXT, CallSlot
from order_agent.jobs.registry import JobRegistry

ROOT = Path(__file__).resolve().parent.parent
PHONES = """phones:
  - {id: robot, name: Test restaurant, to: "sip:robot@203.0.113.5:5070", purpose: restaurant}
  - {id: desk, name: Front desk, to: "sip:desk@203.0.113.6", purpose: staff}
"""
TOKEN = "unit-test-internal"


def _noon() -> datetime:
    return datetime(2026, 12, 9, 12, 0)


class Rig:
    def __init__(self, tmp_path, phones: str | None = PHONES, **settings) -> None:
        if phones is not None:
            (tmp_path / "phones.yaml").write_text(phones, encoding="utf-8")
        self.settings = Settings(**{**dict(
            livekit_url=TEST_URL, livekit_api_key=TEST_KEY, livekit_api_secret=TEST_SECRET, internal_token=TOKEN,
            phones_path=tmp_path / "phones.yaml", reports_dir=tmp_path / "reports"), **settings})
        self.slot, self.lk, self.clock = CallSlot(), FakeLiveKitApi(), FakeClock()
        self.registry = JobRegistry(ROOT / "restaurants")
        self.calls = LiveKitCalls(lambda: self.settings, self.registry, slot=self.slot, api_factory=self.lk.factory,
                                  clock=_noon, sleep=self.clock.sleep)

    def body(self, phone_id="robot", job=0, **overrides) -> dict:
        page = self.registry.page_data(_noon())[job]
        choice = page["choices"][0]["id"]
        return {"job_id": page["job_id"], "choice_id": choice, "fields": dict(page["defaults"][choice]),
                "phone_id": phone_id, **overrides}

    async def call(self, body=None):
        return await asgi(PhoneCallApi(self.calls), "POST", "/api/livekit/phone-call",
                          json.dumps(self.body() if body is None else body).encode(),
                          {"content-type": "application/json"})

    async def item(self, method: str, call_id: str):
        return await asgi(PhoneCallItemApi(self.calls), method, f"/api/livekit/phone-call/{call_id}",
                          path_params={"call_id": call_id})

    async def _internal(self, endpoint, data: dict, **body):
        return await asgi(endpoint(self.calls), "POST", "/internal/livekit/x",
                          json.dumps({"call_id": data["call_id"], "room": data["room"], **body}).encode(),
                          {"x-order-agent-token": TOKEN})

    async def status(self, data, status, attempt=1, result="", detail=""):
        return (await self._internal(InternalPhoneStatus, data, status=status, attempt=str(attempt), result=result,
                                     detail=detail)).status

    async def end(self, data, outcome="no_report", report=""):
        response = await self._internal(InternalCallEnd, data, outcome=outcome, report=report)
        await settle()
        return response.status

    async def alive(self, data) -> int:
        return (await self._internal(InternalPhoneStatus, data, status="alive", attempt="0")).status

    async def run(self, data, secs: float) -> None:
        """Time goes by with an agent that checks in as it must."""
        for _ in range(int(secs / 5)):
            await self.alive(data)
            await self.clock.advance(5)

    async def cancel(self, data, outcome="no_report", report=""):
        """The page's Cancel; the agent then stops and says so."""
        cancelling = asyncio.ensure_future(self.item("DELETE", data["call_id"]))
        await settle()
        await self.end(data, outcome, report)
        return await cancelling

    async def active(self) -> dict:
        data = (await self.call()).json()
        assert self.calls.call_started(data["call_id"], data["room"], "restaurant_order")
        return data

    async def talking(self) -> dict:
        data = await self.active()
        assert await self.status(data, "dialling") == 200
        assert await self.status(data, "answered") == 200
        return data

    def records(self) -> list[dict]:
        folder = self.settings.reports_dir / "phone"
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))]


# --- starting a call


async def test_a_phone_call_reserves_the_slot_and_dispatches_with_the_phone_id(tmp_path):
    rig = Rig(tmp_path)
    response = await rig.call()
    assert response.status == 200
    data = response.json()
    assert set(data) == {"url", "token", "room", "call_id"}
    assert rig.slot.busy
    dispatch = rig.lk.calls("create_dispatch")[0]
    metadata = json.loads(dispatch.metadata)
    assert metadata["phone_id"] == "robot" and metadata["call_id"] == data["call_id"]
    assert set(metadata) == {"call_id", "job_id", "choice_id", "fields", "phone_id"}
    assert "203.0.113.5" not in dispatch.metadata + response.body.decode()  # an address never leaves the server
    (record,) = rig.records()
    assert (record["call_id"], record["state"], record["phone"]["name"]) == (data["call_id"], "open", "Test restaurant")


async def test_the_room_outlives_the_waits_between_attempts(tmp_path):
    """With the page closed only the agent is in the room between two attempts; LiveKit must not close it."""
    rig = Rig(tmp_path)
    await rig.call()
    room = rig.lk.calls("create_room")[0]
    assert room.empty_timeout == room.departure_timeout >= 3 * 30 + 2 * 30
    assert room.max_participants >= 4  # agent, watcher, the phone and one it replaces


async def test_the_watcher_pass_is_hidden_and_listen_only(tmp_path):
    rig = Rig(tmp_path)
    data = (await rig.call()).json()
    claims = jwt.decode(data["token"], TEST_SECRET, algorithms=["HS256"])
    assert claims["sub"] == "watcher-" + data["call_id"]
    assert claims["exp"] - claims["nbf"] == 60
    assert claims["video"] == {"roomJoin": True, "room": data["room"], "canPublish": False, "canSubscribe": True,
                               "canPublishData": False, "hidden": True}


@pytest.mark.parametrize("change", [{"phone_id": "nope"}, {"phone_id": "desk"}, {"phone_id": None}, {"phone_id": 5},
                                    {"phone_id": "sip:me@203.0.113.9"}, {"choice_id": "nope"}])
async def test_only_a_saved_restaurant_phone_can_be_called(tmp_path, change):
    rig = Rig(tmp_path)
    response = await rig.call(rig.body(**change))
    assert response.status == 400 and response.json()["error"] == "bad_request"
    assert not rig.slot.busy and rig.lk.log == [] and rig.records() == []


async def test_an_address_in_the_request_is_ignored(tmp_path):
    rig = Rig(tmp_path)
    assert (await rig.call(rig.body(to="sip:me@203.0.113.9"))).status == 200
    assert "203.0.113.9" not in rig.lk.calls("create_dispatch")[0].metadata


async def test_the_help_line_does_not_phone_anybody(tmp_path):
    rig = Rig(tmp_path)
    assert (await rig.call(rig.body(job=1))).status == 400
    assert not rig.slot.busy


@pytest.mark.parametrize("case", ["no livekit", "broken file", "room fails", "number without a phone company"])
async def test_phone_calls_unavailable(tmp_path, case):
    phones = {"broken file": "phones: 1", "number without a phone company":
              'phones:\n  - {id: robot, name: X, to: "tel:+15550100123", purpose: restaurant}\n'}.get(case, PHONES)
    rig = Rig(tmp_path, phones, **({"livekit_url": None} if case == "no livekit" else {}))
    if case == "room fails":
        rig.lk.fail["create_room"] = OSError("down")
    response = await rig.call()
    assert response.status == 503
    assert response.json() == {"error": "unavailable", "message": UNAVAILABLE_TEXT}
    assert not rig.slot.busy
    if case == "room fails":
        assert rig.records()[0]["result"] == "fault"  # one finished record, also for this one


async def test_one_call_at_a_time_also_for_phones(tmp_path):
    rig = Rig(tmp_path)
    first, second = await asyncio.gather(rig.call(), rig.call())  # the button pressed twice
    assert sorted((first.status, second.status)) == [200, 409]
    assert len(rig.lk.calls("create_dispatch")) == 1 and len(rig.records()) == 1
    browser = await asgi(JoinApi(rig.calls), "POST", "/api/livekit/join", json.dumps(rig.body()).encode(),
                         {"content-type": "application/json"})
    assert (browser.status, browser.json()["message"]) == (409, BUSY_TEXT)


async def test_the_request_rules_of_the_join_pass_hold(tmp_path):
    rig = Rig(tmp_path)
    start = PhoneCallApi(rig.calls)
    assert (await asgi(start, "GET", "/x")).status == 405
    assert (await asgi(start, "POST", "/x", b"{}", {"content-type": "text/plain"})).status == 415
    assert (await asgi(start, "POST", "/x", b" " * 20000, {"content-type": "application/json"})).status == 413
    assert (await asgi(start, "POST", "/x", b"nope", {"content-type": "application/json"})).status == 400


@pytest.mark.parametrize("origin, allowed", [
    ("https://calls.example.com", True), ("http://calls.example.com", True), (None, True),
    ("https://evil.example", False), ("null", False), ("https://calls.example.com.evil.example", False),
    ("https://calls.example.com:8443", False),
])
async def test_another_site_cannot_start_or_stop_a_call(tmp_path, origin, allowed):
    """Review M4. Browsers send Origin with every POST and DELETE; the proxy passes Host on as it came."""
    rig = Rig(tmp_path)
    headers = {"host": "calls.example.com", "content-type": "application/json", **({"origin": origin} if origin else {})}
    body = json.dumps(rig.body()).encode()
    started = await asgi(PhoneCallApi(rig.calls), "POST", "/api/livekit/phone-call", body, headers)
    assert started.status == (200 if allowed else 403) and rig.slot.busy is allowed
    if not allowed:
        assert (await asgi(JoinApi(rig.calls), "POST", "/api/livekit/join", body, headers)).status == 403
        assert started.json()["error"] == "forbidden" and not rig.slot.busy
        data = (await rig.call()).json()
        stopped = await asgi(PhoneCallItemApi(rig.calls), "DELETE", "/x", headers=headers,
                             path_params={"call_id": data["call_id"]})
        assert stopped.status == 403 and rig.slot.busy


# --- what the page sees


async def test_the_page_gets_only_the_names_of_restaurant_phones(tmp_path):
    rig = Rig(tmp_path)
    response = await asgi(JobsApi(rig.calls), "GET", "/api/livekit/jobs")
    order, help_line = response.json()
    assert order["phones"] == [{"id": "robot", "name": "Test restaurant"}]
    assert "phones" not in help_line
    assert "203.0.113" not in response.body.decode()


@pytest.mark.parametrize("phones", [None, "phones: 1", PHONES.replace("purpose: restaurant", "purpose: staff")])
async def test_without_restaurant_phones_the_page_is_as_before(tmp_path, phones):
    rig = Rig(tmp_path, phones)
    response = await asgi(JobsApi(rig.calls), "GET", "/api/livekit/jobs")
    assert response.status == 200 and response.json() == rig.registry.page_data(_noon())


async def test_the_page_follows_the_call_to_its_result(tmp_path):
    rig = Rig(tmp_path)
    data = await rig.active()

    async def seen():
        response = await rig.item("GET", data["call_id"])
        assert response.status == 200
        return response.json()

    assert (await seen()) == {"phone": "Test restaurant", "step": "starting", "attempt": 0, "attempts": 3, "result": "",
                              "how_ended": "", "outcome": "no_report"}
    await rig.status(data, "dialling")
    await rig.status(data, "ringing")
    assert ((await seen())["step"], (await seen())["attempt"]) == ("ringing", 1)
    await rig.status(data, "waiting_retry", result="busy", detail="sip 486")
    assert ((await seen())["step"], (await seen())["result"]) == ("waiting_retry", "busy")
    await rig.status(data, "dialling", 2)
    assert ((await seen())["attempt"], (await seen())["result"]) == (2, "")
    await rig.status(data, "finished", 2, result="declined", detail="sip 603")
    assert ((await seen())["step"], (await seen())["result"]) == ("ending", "declined")  # the next call is still refused
    await rig.end(data)
    assert ((await seen())["step"], (await seen())["result"]) == ("finished", "declined")  # also after the call
    assert (await rig.item("GET", "nope")).status == 404
    assert (await rig.item("POST", data["call_id"])).status == 405


async def test_a_badly_encoded_phones_file_leaves_browser_calls_alone(tmp_path):
    rig = Rig(tmp_path, None)
    rig.settings.phones_path.write_bytes(PHONES.encode("utf-16"))
    response = await asgi(JobsApi(rig.calls), "GET", "/api/livekit/jobs")
    assert response.status == 200 and "phones" not in response.json()[0]
    assert (await rig.call()).status == 503
    joined = await asgi(JoinApi(rig.calls), "POST", "/api/livekit/join", json.dumps(rig.body()).encode(),
                        {"content-type": "application/json"})
    assert joined.status == 200


# --- the agent's status posts


async def test_status_posts_need_the_token_and_the_current_call(tmp_path):
    rig = Rig(tmp_path)
    data = (await rig.call()).json()
    assert await rig.status(data, "dialling") == 409  # not started yet
    assert rig.calls.call_started(data["call_id"], data["room"], "restaurant_order")
    response = await asgi(InternalPhoneStatus(rig.calls), "POST", "/x", b"{}", {})
    assert response.status == 403
    assert await rig.status({**data, "call_id": "other"}, "dialling") == 409
    assert await rig.status(data, "nonsense") == 400
    assert await rig.status(data, "dialling", "x") == 400
    assert await rig.status(data, "finished", 1, result="nonsense") == 400
    assert await rig.status(data, "dialling") == 200


async def test_call_end_closes_the_record_deletes_the_room_then_frees_the_slot(tmp_path):
    rig = Rig(tmp_path)
    data = await rig.talking()
    held = []
    delete = rig.lk.room.delete_room

    async def deleting(req):
        held.append(rig.slot.busy)
        return await delete(req)

    rig.lk.room.delete_room = deleting
    assert await rig.end(data, "ordered", "r.json") == 200
    assert held == [True] and not rig.slot.busy  # the phone's line is released before the next call may start
    (record,) = rig.records()
    assert (record["state"], record["result"], record["outcome"], record["report"]) == (
        "finished", "answered", "ordered", "r.json")
    assert await rig.end(data, "ordered", "r.json") == 200  # a repeated call-end changes nothing
    assert len(rig.lk.calls("delete_room")) == 1


# --- cancelling


async def test_cancel_deletes_the_room_and_refuses_the_next_dialling(tmp_path):
    rig = Rig(tmp_path)
    data = await rig.active()
    await rig.status(data, "dialling")
    await rig.status(data, "waiting_retry", result="busy")
    response = await rig.cancel(data)
    assert response.status == 200 and response.json()["result"] == "cancelled"
    assert {r.room for r in rig.lk.calls("delete_room")} == {data["room"]} and not rig.slot.busy
    assert await rig.status(data, "dialling", 2) == 409  # US2 scenario 5: no further call is made
    (record,) = rig.records()
    assert (record["result"], len(record["attempts"])) == ("cancelled", 1)


async def test_cancel_refuses_dialling_while_the_room_is_still_being_deleted(tmp_path):
    rig = Rig(tmp_path)
    data = await rig.active()
    gate = asyncio.Event()
    delete = rig.lk.room.delete_room

    async def slow(req):
        await gate.wait()
        return await delete(req)

    rig.lk.room.delete_room = slow
    cancelling = asyncio.ensure_future(rig.item("DELETE", data["call_id"]))
    await settle()
    assert rig.slot.busy and await rig.status(data, "dialling") == 409
    assert await rig.end(data, "call_dropped", "r.json") == 200
    gate.set()
    assert (await cancelling).status == 200
    assert not rig.slot.busy and rig.records()[0]["report"] == "r.json"


async def test_after_a_cancel_the_slot_waits_for_the_agent_and_a_second_look_at_the_room(tmp_path):
    """Review I2: the Cancel may come just after the agent was allowed to dial; its request then opens the room again."""
    rig = Rig(tmp_path)
    data = await rig.active()
    await rig.status(data, "dialling")
    cancelling = asyncio.ensure_future(rig.item("DELETE", data["call_id"]))
    await settle()
    assert len(rig.lk.calls("delete_room")) == 1 and rig.slot.busy and not cancelling.done()
    await rig.clock.advance(5)  # the page is not kept waiting for ever
    assert (await cancelling).json()["step"] == "ending" and rig.slot.busy
    await rig.clock.advance(10)  # the agent never said that it stopped
    assert len(rig.lk.calls("delete_room")) == 2 and not rig.slot.busy
    assert (await rig.item("GET", data["call_id"])).json()["step"] == "finished"


@pytest.mark.parametrize("how", ["cancel", "time limit", "call-end"])
async def test_the_slot_is_held_until_livekit_says_the_room_is_gone(tmp_path, how):
    rig = Rig(tmp_path)
    data = await rig.talking()
    rig.lk.participants = ["agent-1", "phone"]
    rig.lk.fail["delete_room"] = OSError("down")
    cancelling = asyncio.ensure_future(rig.item("DELETE", data["call_id"])) if how == "cancel" else None
    if how == "time limit":
        await rig.run(data, CEILING_SECS)
    await settle()
    await rig.end(data, "call_dropped", "r.json")
    tries = len(rig.lk.calls("delete_room"))
    await rig.clock.advance(ROOM_GONE_SECS * 10)
    assert rig.slot.busy and len(rig.lk.calls("delete_room")) > tries + 5
    assert (await rig.item("GET", data["call_id"])).json()["step"] == "ending"
    assert (await rig.call()).status == 409
    rig.lk.fail["delete_room"] = api.ServerError(api.ServerErrorCode.NOT_FOUND, "no such room", status=404)
    await rig.clock.advance(30)
    assert not rig.slot.busy and (await rig.item("GET", data["call_id"])).json()["step"] == "finished"
    if cancelling is not None:
        assert (await cancelling).json()["step"] == "ending"  # what it was when the page had to be answered


async def test_cancel_before_the_agent_started(tmp_path):
    rig = Rig(tmp_path)
    data = (await rig.call()).json()
    assert (await rig.item("DELETE", data["call_id"])).status == 200
    assert rig.calls.call_started(data["call_id"], data["room"], "restaurant_order") is False
    await rig.clock.advance(RESERVE_SECS + 1)
    assert len(rig.lk.calls("delete_room")) == 1 and rig.records()[0]["result"] == "cancelled"


async def test_the_report_of_a_conversation_the_tester_ended_is_still_noted(tmp_path):
    rig = Rig(tmp_path)
    data = await rig.talking()
    await rig.cancel(data, "call_dropped", "r.json")
    (record,) = rig.records()
    assert (record["result"], record["outcome"], record["report"]) == ("cancelled", "call_dropped", "r.json")


async def test_cancel_takes_only_a_phone_call_by_its_id(tmp_path):
    rig = Rig(tmp_path)
    joined = await asgi(JoinApi(rig.calls), "POST", "/api/livekit/join", json.dumps(rig.body()).encode(),
                        {"content-type": "application/json"})
    assert (await rig.item("DELETE", joined.json()["call_id"])).status == 404  # a browser call hangs up itself
    assert (await rig.item("DELETE", "nope")).status == 404 and rig.slot.busy


async def test_cancelling_a_finished_call_shows_its_result(tmp_path):
    rig = Rig(tmp_path)
    data = await rig.talking()
    await rig.end(data, "ordered", "r.json")
    response = await rig.item("DELETE", data["call_id"])
    assert (response.status, response.json()["result"]) == (200, "answered")


# --- safety checks (T007)


async def _checks(rig, data, count: int) -> None:
    await rig.run(data, FIRST_CHECK_SECS + (count - 1) * RECHECK_SECS)


async def test_nobody_in_the_room_is_normal_while_dialling_and_waiting(tmp_path):
    rig = Rig(tmp_path)
    data = await rig.active()
    await rig.status(data, "dialling")
    rig.lk.participants = ["agent-1"]  # the page is closed and no phone has answered
    await _checks(rig, data, 3)
    assert rig.slot.busy
    await rig.status(data, "waiting_retry", result="busy")
    await rig.run(data, 3 * RECHECK_SECS)
    assert rig.slot.busy


async def test_the_page_closing_does_not_end_the_talk(tmp_path):
    rig = Rig(tmp_path)
    data = await rig.talking()
    rig.lk.participants = ["agent-1", "phone"]
    await _checks(rig, data, 4)
    assert rig.slot.busy


@pytest.mark.parametrize("participants", [["agent-1", "watcher-x"], ["watcher-x", "phone"], ["watcher-x"], None],
                         ids=["no phone", "no agent", "only the watcher", "room gone"])
async def test_the_watcher_is_not_the_caller(tmp_path, participants):
    rig = Rig(tmp_path)
    data = await rig.talking()
    rig.lk.participants = participants
    await _checks(rig, data, 1)
    assert rig.slot.busy
    await rig.run(data, RECHECK_SECS)
    assert not rig.slot.busy
    assert [r.room for r in rig.lk.calls("delete_room")] == [data["room"]]  # also hangs up a phone left alone
    (record,) = rig.records()
    assert (record["state"], record["result"], record["attempts"][0]["result"]) == ("finished", "fault", "answered")


async def test_an_agent_that_crashes_while_dialling_is_noticed(tmp_path):
    rig = Rig(tmp_path)
    data = await rig.active()
    await rig.status(data, "dialling")
    await rig.clock.advance(15)
    assert rig.slot.busy
    await rig.clock.advance(5)
    assert not rig.slot.busy and rig.records()[0]["result"] == "fault"


async def test_an_agent_that_dies_during_the_talk_leaves_nobody_on_the_line(tmp_path):
    """Review M6: about 20 s, whatever LiveKit says about the room."""
    rig = Rig(tmp_path)
    data = await rig.talking()
    rig.lk.participants = ["agent-1", "phone"]
    await rig.run(data, 100)
    assert rig.slot.busy
    await rig.clock.advance(20)
    assert [r.room for r in rig.lk.calls("delete_room")] == [data["room"]] and not rig.slot.busy
    assert rig.records()[0]["result"] == "fault"
    assert await rig.alive(data) == 409  # if it was only slow: it must hang up


async def test_the_agents_process_gets_time_to_load_before_its_first_check_in(tmp_path):
    rig = Rig(tmp_path)
    await rig.active()
    await rig.clock.advance(55)
    assert rig.slot.busy
    await rig.clock.advance(5)
    assert not rig.slot.busy


async def test_check_ins_change_nothing_in_the_record(tmp_path):
    rig = Rig(tmp_path)
    data = await rig.talking()
    before = rig.records()
    assert await rig.alive(data) == 200 and rig.records() == before
    assert await rig.alive({**data, "room": "other"}) == 409


async def test_an_agent_that_never_starts_closes_the_record(tmp_path):
    rig = Rig(tmp_path)
    await rig.call()
    await rig.clock.advance(RESERVE_SECS)
    assert not rig.slot.busy and rig.records()[0]["result"] == "fault"


async def test_the_30_minute_limit_ends_a_phone_call(tmp_path):
    rig = Rig(tmp_path)
    data = await rig.talking()
    rig.lk.participants = ["agent-1", "phone"]
    await rig.run(data, CEILING_SECS)
    await rig.end(data, "call_dropped", "r.json")
    assert not rig.slot.busy
    (record,) = rig.records()
    assert (record["result"], record["how_ended"]) == ("answered", "time_limit")


async def test_calls_left_behind_are_hung_up_before_a_new_one_can_start(tmp_path):
    old = Rig(tmp_path)
    data = await old.talking()  # ... and the web app is killed
    rig = Rig(tmp_path)
    rig.calls.recover()
    assert old.records()[0]["state"] == "open"  # only a real start may touch the records
    rig.calls.recover_wanted = True
    rig.lk.fail["delete_room"] = OSError("down")
    assert (await rig.call()).status == 409  # the first request already finds it out
    assert rig.records()[0]["state"] == "open"  # the line may still be up
    assert await rig.alive(data) == 409  # the old call's agent is told to hang up
    del rig.lk.fail["delete_room"]
    await rig.clock.advance(10)
    assert [r.room for r in rig.lk.calls("delete_room")][-1] == data["room"]
    assert rig.records()[0]["result"] == "fault" and not rig.slot.busy
    assert (await rig.call()).status == 200


@pytest.mark.parametrize("serves", [True, False])
def test_only_a_web_app_that_got_its_port_touches_the_records(tmp_path, monkeypatch, serves):
    """Review M7: uvicorn starts the app, then fails to open the port and stops it at once."""
    monkeypatch.setattr("order_agent.heads.livekit.web.RECOVER_DELAY_SECS", 0.1)
    rig = Rig(tmp_path)
    PhoneRecords(rig.settings.reports_dir / "phone").open(
        "0b7f6a1e-0000-4000-8000-000000000001", SavedPhone("robot", "X", "restaurant", "sip", "u", "h"),
        job_id="restaurant_order", choice_id="x", attempts_allowed=3)
    app = FastAPI()
    register_livekit(app, calls=rig.calls, recover=True)
    with TestClient(app):
        if serves:
            time.sleep(0.5)
    assert rig.records()[0]["state"] == ("finished" if serves else "open")


def test_the_routes_are_registered(tmp_path):
    rig = Rig(tmp_path)
    app = FastAPI()
    register_livekit(app, calls=rig.calls)
    client = TestClient(app)
    assert client.post("/api/livekit/phone-call", json=rig.body(phone_id="nope")).status_code == 400
    assert client.get("/api/livekit/phone-call/nope").status_code == 404
    assert client.delete("/api/livekit/phone-call/nope").status_code == 404
    assert client.post("/internal/livekit/phone-status", json={}).status_code == 403
