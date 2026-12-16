"""Incoming phone calls on the web app (spec 012 T020, FR-008, US5): the slot, the busy signal's record, the safety checks
and recovery. Fake LiveKit API and clock: no network."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from loguru import logger

from livekit_web_fakes import asgi, settle
from order_agent.heads.livekit.phone.rooms import incoming_call_id
from order_agent.heads.livekit.web import InternalPhoneIn, register_livekit
from test_phone_web import TOKEN, Rig

ROOM = "order-agent-phone-in_helpline_abc"


class InRig(Rig):
    async def ring(self, room=ROOM, job_id="help_line", choice_id="bundu_khan", token=TOKEN) -> int:
        body = json.dumps({"room": room, "job_id": job_id, "choice_id": choice_id}).encode()
        return (await asgi(InternalPhoneIn(self.calls), "POST", "/internal/livekit/phone-in", body,
                           {"x-order-agent-token": token})).status


def _call(room=ROOM) -> dict:
    return {"call_id": incoming_call_id(room), "room": room}


async def test_a_customer_takes_the_slot_and_gets_one_record(tmp_path):
    rig = InRig(tmp_path)
    assert await rig.ring() == 200
    assert rig.slot.busy
    (record,) = rig.records()
    assert (record["call_id"], record["direction"], record["state"]) == (_call()["call_id"], "incoming", "open")
    assert record["phone"] == {"id": "line", "name": "Help line"}
    assert (record["job_id"], record["choice_id"], record["step"]) == ("help_line", "bundu_khan", "ringing")
    assert await rig.status(_call(), "answered") == 200
    await rig.end(_call(), "answered", "r.json")
    (record,) = rig.records()
    assert (record["state"], record["result"], record["how_ended"]) == ("finished", "answered", "completed")
    assert (record["outcome"], record["report"], len(record["attempts"])) == ("answered", "r.json", 1)
    assert record["attempts"][0]["answered_at"] and not rig.slot.busy
    assert [r.room for r in rig.lk.calls("delete_room")] == [ROOM]


async def test_a_caller_who_gives_up_while_it_rings(tmp_path):
    rig = InRig(tmp_path)
    await rig.ring()
    await rig.status(_call(), "finished", result="no_answer")
    await rig.end(_call())
    (record,) = rig.records()
    assert (record["result"], record["how_ended"], record["talk_secs"]) == ("no_answer", "not_answered", 0)


@pytest.mark.parametrize("busy_with", ["a browser call", "an outgoing call", "another customer"])
async def test_a_second_caller_is_busy_and_the_first_call_goes_on(tmp_path, busy_with):
    rig = InRig(tmp_path)
    if busy_with == "a browser call":
        rig.slot.try_acquire()
    elif busy_with == "an outgoing call":
        first = await rig.talking()
    else:
        first = _call("order-agent-phone-in_helpline_first")
        await rig.ring(first["room"])
        await rig.status(first, "answered")
    assert await rig.ring() == 409
    assert await rig.ring() == 409  # LiveKit may offer the call again: still one record
    records = {r["call_id"]: r for r in rig.records()}
    busy = records.pop(_call()["call_id"])
    assert (busy["state"], busy["result"], busy["how_ended"]) == ("finished", "busy", "not_answered")
    assert [a["result"] for a in busy["attempts"]] == ["busy"] and busy["ended_at"] and rig.slot.busy
    assert rig.lk.calls("delete_room") == []
    if busy_with != "a browser call":
        assert rig.calls.phone_view(first["call_id"])["step"] == "answered"
        assert await rig.status(first, "alive", attempt=0) == 200
        assert [r["state"] for r in records.values()] == ["open"]


async def test_the_same_call_offered_again_is_still_the_current_one(tmp_path):
    rig = InRig(tmp_path)
    assert await rig.ring() == await rig.ring() == 200
    assert len(rig.records()) == 1


async def test_a_call_that_is_over_cannot_come_back(tmp_path):
    """The agent crashed: the room may be offered to it again before it is gone."""
    rig = InRig(tmp_path)
    await rig.ring()
    await rig.end(_call())
    assert await rig.ring() == 409
    assert len(rig.records()) == 1 and rig.records()[0]["result"] == "fault" and not rig.slot.busy


@pytest.mark.parametrize("change", [{"job_id": "restaurant_order"}, {"job_id": "nope"}, {"choice_id": "nope"},
                                    {"room": "call-123"}, {"room": "order-agent-test-phone-in_helpline_x"}, {"room": ""}])
async def test_only_our_own_line_and_its_job_are_let_in(tmp_path, change):
    rig = InRig(tmp_path)
    assert await rig.ring(**change) == 400
    assert not rig.slot.busy and rig.records() == []


async def test_only_the_agent_may_ask(tmp_path):
    rig = InRig(tmp_path)
    assert await rig.ring(token="wrong") == 403
    assert not rig.slot.busy


async def test_browser_and_phone_calls_are_busy_while_a_customer_is_on_the_line(tmp_path):
    rig = InRig(tmp_path)
    await rig.ring()
    assert (await rig.call()).status == 409


async def test_an_agent_that_crashes_closes_the_record_and_frees_the_line(tmp_path):
    """US5 scenario 2."""
    rig = InRig(tmp_path)
    await rig.ring()
    await rig.status(_call(), "answered")
    await rig.run(_call(), 30)
    await rig.clock.advance(25)
    await settle()
    (record,) = rig.records()
    assert (record["state"], record["result"], record["how_ended"]) == ("finished", "fault", "fault")
    assert not rig.slot.busy and [r.room for r in rig.lk.calls("delete_room")] == [ROOM]


async def test_a_call_left_behind_by_the_last_web_app_is_hung_up(tmp_path):
    """Its room's name is not in the record; it is found among LiveKit's rooms."""
    before = InRig(tmp_path)
    await before.ring()
    rig = InRig(tmp_path)
    rig.lk.rooms = ["order-agent-phone-in_helpline_other", "call-x", ROOM]
    rig.lk.fail["list_rooms"] = OSError("down")
    rig.calls.recover_wanted = True
    rig.calls.recover()
    await settle()
    assert rig.slot.busy and rig.records()[0]["state"] == "open"  # LiveKit cannot say yet
    rig.lk.fail.clear()
    await rig.clock.advance(2)
    assert [r.room for r in rig.lk.calls("delete_room")] == [ROOM]
    assert rig.records()[0]["how_ended"] == "fault" and not rig.slot.busy


async def test_a_left_call_without_a_room_is_just_closed(tmp_path):
    await InRig(tmp_path).ring()
    rig = InRig(tmp_path)
    rig.calls.recover_wanted = True
    rig.calls.recover()
    await settle()
    assert rig.lk.calls("delete_room") == [] and rig.records()[0]["state"] == "finished" and not rig.slot.busy


async def test_the_rooms_name_is_in_no_record_and_no_log(tmp_path):
    """LiveKit names the room; nothing of ours repeats it, so a caller's number could not get in that way either."""
    rig = InRig(tmp_path)
    rig.lk.fail["delete_room"] = OSError("down")
    lines = []
    sink = logger.add(lines.append, level=0)
    try:
        await rig.ring()
        await rig.ring("order-agent-phone-in_helpline_def")
        await rig.end(_call())
        await rig.clock.advance(60)
    finally:
        logger.remove(sink)
    assert len(rig.records()) == 2
    assert "phone-in_helpline" not in "".join(lines) + json.dumps(rig.records())


def test_the_app_serves_it(tmp_path):
    app = FastAPI()
    register_livekit(app, calls=InRig(tmp_path).calls)
    assert TestClient(app).post("/internal/livekit/phone-in", json={}).status_code == 403


@pytest.mark.parametrize("when", ["before the recovery is done", "after it"])
async def test_a_report_that_comes_after_a_restart_is_still_attached(tmp_path, when):
    """Review M8: the agent hears 409 from the new web app, writes its report and posts call-end."""
    before = InRig(tmp_path)
    await before.ring()
    await before.status(_call(), "answered")
    rig = InRig(tmp_path)
    rig.lk.rooms = [ROOM]
    rig.lk.fail["delete_room"] = OSError("down")
    rig.calls.recover_wanted = True
    rig.calls.recover()
    await settle()
    if when == "after it":
        rig.lk.fail.clear()
        await rig.clock.advance(5)
        assert rig.records()[0]["state"] == "finished"
    await rig.end(_call(), "call_dropped", "late.json")
    rig.lk.fail.clear()
    await rig.clock.advance(5)
    (record,) = rig.records()
    assert (record["state"], record["result"], record["how_ended"]) == ("finished", "fault", "fault")
    assert (record["outcome"], record["report"]) == ("call_dropped", "late.json")
    await rig.end(_call(), "answered", "other.json")  # only the first one counts
    assert rig.records()[0]["report"] == "late.json"
