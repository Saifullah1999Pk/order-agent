"""A caller handed over to a person: the web app's side (spec 012 T026, T027, FR-010, US5). Once the agent has said so the
call is the web app's: it ends it when one of the two has gone, and the record tells the whole story."""

import pytest

from livekit_web_fakes import settle
from order_agent.heads.livekit.web import CEILING_SECS
from test_phone_in_web import ROOM, InRig, _call

BOTH = ["sip_0a1b", "staff"]


class HandRig(InRig):
    async def talking_to_agent(self) -> dict:
        assert await self.ring() == 200
        assert await self.status(_call(), "answered") == 200
        self.lk.participants = ["agent-1", "sip_0a1b"]
        return _call()

    async def handed_over(self, report=True) -> dict:
        data = await self.talking_to_agent()
        await self.run(data, 20)
        assert await self.status(data, "staff_dialling", detail="desk") == 200
        await self.clock.advance(5)
        assert await self.status(data, "handed_over", result="answered") == 200
        self.lk.participants = list(BOTH)
        if report:
            await self.end(data, "handed_over", "r.json")  # the agent has left
        return data


async def test_the_call_goes_on_without_the_agent(tmp_path):
    rig = HandRig(tmp_path)
    await rig.handed_over()
    await rig.clock.advance(120)  # no check-ins any more
    (record,) = rig.records()
    assert record["state"] == "open" and rig.slot.busy and rig.lk.calls("delete_room") == []
    assert await rig.ring("order-agent-phone-in_helpline_other") == 409  # the line is still one line
    assert record["handed_over"] is True and (record["outcome"], record["report"]) == ("handed_over", "r.json")


@pytest.mark.parametrize("left", [["staff"], ["sip_0a1b"], [], None])
async def test_it_ends_when_one_of_the_two_has_gone(tmp_path, left):
    rig = HandRig(tmp_path)
    await rig.handed_over()
    await rig.clock.advance(60)
    rig.lk.participants = left
    await rig.clock.advance(5)
    await settle()
    assert [r.room for r in rig.lk.calls("delete_room")] == [ROOM] and not rig.slot.busy  # the other one is hung up
    (record,) = rig.records()
    assert (record["state"], record["result"], record["how_ended"]) == ("finished", "answered", "handed_over")
    assert (record["handed_over"], record["outcome"], record["report"]) == (True, "handed_over", "r.json")
    assert record["staff"] == {"id": "desk", "name": "Front desk"}
    assert [(a["number"], a["result"]) for a in record["staff_attempts"]] == [(1, "answered")]
    assert record["staff_attempts"][0]["ended_at"] == record["ended_at"]
    assert "203.0.113" not in str(record)


async def test_the_slot_waits_until_the_room_is_gone(tmp_path):
    rig = HandRig(tmp_path)
    await rig.handed_over()
    rig.lk.participants = ["staff"]
    rig.lk.fail["delete_room"] = OSError("down")
    await rig.clock.advance(30)
    assert rig.slot.busy
    rig.lk.fail.clear()
    await rig.clock.advance(20)
    assert not rig.slot.busy


async def test_livekit_out_of_reach_ends_nothing(tmp_path):
    rig = HandRig(tmp_path)
    await rig.handed_over()
    rig.lk.fail["list_participants"] = OSError("down")
    await rig.clock.advance(60)
    assert rig.slot.busy and rig.records()[0]["state"] == "open"


async def test_the_time_limit_still_holds_from_the_calls_start(tmp_path):
    rig = HandRig(tmp_path)
    await rig.handed_over()
    await rig.clock.advance(CEILING_SECS - 25 - 10)
    assert rig.slot.busy
    await rig.clock.advance(30)
    await settle()
    assert not rig.slot.busy
    (record,) = rig.records()
    assert record["how_ended"] == "time_limit" and record["handed_over"] is True


async def test_the_agents_call_end_may_come_last(tmp_path):
    rig = HandRig(tmp_path)
    data = await rig.handed_over(report=False)
    rig.lk.participants = ["staff"]
    await rig.clock.advance(25)
    await rig.end(data, "handed_over", "r.json")
    (record,) = rig.records()
    assert (record["how_ended"], record["outcome"], record["report"]) == ("handed_over", "handed_over", "r.json")


async def test_an_agent_that_is_still_in_the_room_is_not_a_phone(tmp_path):
    rig = HandRig(tmp_path)
    await rig.handed_over()
    rig.lk.participants = ["agent-1", "staff"]
    await rig.clock.advance(5)
    assert not rig.slot.busy


async def test_an_agent_that_is_gone_without_a_word_has_left_too(tmp_path):
    """Killed after its post: no call-end comes, and no check-ins."""
    rig = HandRig(tmp_path)
    await rig.handed_over(report=False)
    await rig.clock.advance(60)
    assert rig.slot.busy and rig.records()[0]["state"] == "open"
    rig.lk.participants = ["staff"]
    await rig.clock.advance(5)
    assert not rig.slot.busy and rig.records()[0]["how_ended"] == "handed_over"


async def _our_answer_was_lost(rig) -> dict:
    """We took the call over, but the agent has not heard so: it is still there, checks in, and the staff hang up."""
    data = await rig.handed_over(report=False)
    rig.lk.participants = ["agent-1", "sip_0a1b"]
    await rig.run(data, 10)
    return data


async def test_a_lost_answer_does_not_end_the_customers_call(tmp_path):
    """Review M4."""
    rig = HandRig(tmp_path)
    data = await _our_answer_was_lost(rig)
    assert rig.slot.busy and rig.lk.calls("delete_room") == []
    assert await rig.status(data, "staff_finished", result="no_answer", detail="left") == 200
    await rig.run(data, 60)  # the agent goes on helping
    assert rig.slot.busy
    await rig.end(data, "answered", "r.json")
    (record,) = rig.records()
    assert (record["handed_over"], record["how_ended"], record["outcome"]) == (False, "completed", "answered")
    assert [(a["result"], a["detail"]) for a in record["staff_attempts"]] == [("no_answer", "left")]
    assert not rig.slot.busy


async def test_a_lost_answer_and_the_customer_leaves(tmp_path):
    rig = HandRig(tmp_path)
    data = await _our_answer_was_lost(rig)
    await rig.end(data, "call_dropped", "r.json")  # an agent that has handed the call over says so
    (record,) = rig.records()
    assert (record["state"], record["handed_over"], record["how_ended"]) == ("finished", False, "dropped")
    assert not rig.slot.busy


async def test_an_attempt_that_is_over_is_not_changed(tmp_path):
    """The agent reports the end of a try whose beginning we may never have noted."""
    rig = HandRig(tmp_path)
    data = await rig.talking_to_agent()
    assert await rig.status(data, "staff_finished", result="fault", detail="not confirmed") == 200
    assert rig.records()[0]["staff_attempts"] == []
    await rig.status(data, "staff_dialling", detail="desk")
    await rig.status(data, "staff_finished", result="busy", detail="sip 486")
    await rig.status(data, "staff_finished", attempt=2, result="fault", detail="not confirmed")
    assert [a["result"] for a in rig.records()[0]["staff_attempts"]] == ["busy"]


async def test_a_restarted_web_app_ends_it(tmp_path):
    await HandRig(tmp_path).handed_over()
    rig = InRig(tmp_path)
    rig.lk.rooms = [ROOM]
    rig.calls.recover_wanted = True
    rig.calls.recover()
    await settle()
    assert [r.room for r in rig.lk.calls("delete_room")] == [ROOM] and not rig.slot.busy
    (record,) = rig.records()
    assert record["state"] == "finished" and record["handed_over"] and record["report"] == "r.json"
    assert record["staff_attempts"][0]["ended_at"]


async def test_staff_who_are_not_free_are_in_the_record_and_the_call_goes_on(tmp_path):
    rig = HandRig(tmp_path)
    data = await rig.talking_to_agent()
    for number, (result, detail) in enumerate([("busy", "sip 486"), ("no_answer", "silent")], 1):
        assert await rig.status(data, "staff_dialling", attempt=number, detail="desk") == 200
        assert await rig.status(data, "staff_finished", attempt=number, result=result, detail=detail) == 200
    assert rig.calls.phone_view(data["call_id"])["step"] == "answered"
    await rig.end(data, "answered", "r.json")
    (record,) = rig.records()
    assert (record["result"], record["how_ended"], record["handed_over"]) == ("answered", "completed", False)
    assert [(a["result"], a["detail"]) for a in record["staff_attempts"]] == [("busy", "sip 486"), ("no_answer", "silent")]
    assert len(record["attempts"]) == 1


async def test_a_caller_who_leaves_while_staff_ring(tmp_path):
    rig = HandRig(tmp_path)
    data = await rig.talking_to_agent()
    await rig.status(data, "staff_dialling", detail="desk")
    await rig.end(data, "call_dropped", "r.json")
    (record,) = rig.records()
    assert (record["how_ended"], record["handed_over"]) == ("dropped", False)
    assert [(a["result"], a["detail"]) for a in record["staff_attempts"]] == [("no_answer", "cancelled")]
    assert record["staff_attempts"][0]["ended_at"] == record["ended_at"]


@pytest.mark.parametrize("phone_id", ["robot", "nope", ""])
async def test_only_a_saved_staff_phone_may_be_rung(tmp_path, phone_id):
    rig = HandRig(tmp_path)
    data = await rig.talking_to_agent()
    assert await rig.status(data, "staff_dialling", detail=phone_id) == 400
    assert rig.records()[0]["staff_attempts"] == []


async def test_a_call_to_a_restaurant_is_never_handed_over(tmp_path):
    """Decision 4."""
    rig = HandRig(tmp_path)
    data = await rig.talking()
    for status in ("staff_dialling", "staff_finished", "handed_over"):
        assert await rig.status(data, status, detail="desk", result="answered") == 400
