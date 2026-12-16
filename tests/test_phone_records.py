"""One record per phone call (spec 012 US5, FR-011): written by the web app only, always closed, names only."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from order_agent.heads.livekit.phone.phones import SavedPhone
from order_agent.heads.livekit.phone.records import PhoneRecords

PHONE = SavedPhone("robot", "Test restaurant", "restaurant", "sip", "secret-user", "203.0.113.5:5070")
CALL = "0b7f6a1e-0000-4000-8000-000000000001"


class Rig:
    def __init__(self, tmp_path) -> None:
        self.time = datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc)
        self.dir = tmp_path / "reports" / "phone"
        self.records = PhoneRecords(self.dir, now=lambda: self.time)

    def after(self, secs: float) -> None:
        self.time += timedelta(seconds=secs)

    def open(self, call_id: str = CALL):
        return self.records.open(call_id, PHONE, job_id="restaurant_order", choice_id="bundu_khan", attempts_allowed=3)

    def saved(self) -> list[dict]:
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(self.dir.glob("*.json"))]


def test_a_call_that_is_answered_on_the_second_attempt(tmp_path):
    rig = Rig(tmp_path)
    record = rig.open()
    assert rig.saved()[0]["state"] == "open" and rig.saved()[0]["phone"] == {"id": "robot", "name": "Test restaurant"}
    rig.records.status(record, "dialling", 1)
    rig.after(2)
    rig.records.status(record, "ringing", 1)
    rig.after(3)
    rig.records.status(record, "waiting_retry", 1, result="busy", detail="sip 486")
    rig.after(30)
    rig.records.status(record, "dialling", 2)
    rig.after(5)
    rig.records.status(record, "answered", 2)
    rig.after(60)
    rig.records.close(record, outcome="ordered", report="20261216-090040.json")
    (saved,) = rig.saved()
    assert saved["direction"] == "outgoing" and saved["job_id"] == "restaurant_order"
    assert (saved["state"], saved["result"], saved["how_ended"]) == ("finished", "answered", "completed")
    assert (saved["outcome"], saved["report"], saved["handed_over"]) == ("ordered", "20261216-090040.json", False)
    assert saved["talk_secs"] == 60
    assert [(a["number"], a["result"], a["detail"]) for a in saved["attempts"]] == [(1, "busy", "sip 486"), (2, "answered", "")]
    assert saved["attempts"][0]["ended_at"] < saved["attempts"][1]["started_at"]
    assert saved["started_at"] == "2026-12-16T09:00:00+00:00" and saved["ended_at"] == "2026-12-16T09:01:40+00:00"


def test_a_call_nobody_answered(tmp_path):
    rig = Rig(tmp_path)
    record = rig.open()
    for number in (1, 2, 3):
        rig.records.status(record, "dialling", number)
        rig.after(12)
        rig.records.status(record, "finished" if number == 3 else "waiting_retry", number, result="no_answer")
    rig.records.close(record, outcome="no_report")
    (saved,) = rig.saved()
    assert (saved["result"], saved["how_ended"], saved["talk_secs"]) == ("no_answer", "not_answered", 0)
    assert len(saved["attempts"]) == 3 and saved["report"] == ""


def test_an_attempt_whose_end_was_never_posted_is_closed_by_the_next_one(tmp_path):
    """Review M1: the waiting_retry post got lost."""
    rig = Rig(tmp_path)
    record = rig.open()
    rig.records.status(record, "dialling", 1)
    rig.after(40)
    rig.records.status(record, "dialling", 2)
    first = record.attempts[0]
    assert (first.result, first.detail) == ("no_answer", "status lost") and first.ended_at is not None
    rig.records.status(record, "answered", 2)
    rig.records.close(record, outcome="ordered", report="x.json")
    assert [a.result for a in record.attempts] == ["no_answer", "answered"]


def test_voicemail_replaces_the_answered_result(tmp_path):
    rig = Rig(tmp_path)
    record = rig.open()
    rig.records.status(record, "dialling", 1)
    rig.records.status(record, "answered", 1)
    rig.after(8)
    rig.records.status(record, "finished", 1, result="voicemail")
    rig.records.close(record, outcome="call_dropped", report="x.json")
    (saved,) = rig.saved()
    assert [a["result"] for a in saved["attempts"]] == ["voicemail"]
    assert (saved["result"], saved["how_ended"], saved["talk_secs"]) == ("voicemail", "voicemail", 8)


def test_the_restaurant_hung_up(tmp_path):
    rig = Rig(tmp_path)
    record = rig.open()
    rig.records.status(record, "dialling", 1)
    rig.records.status(record, "answered", 1)
    rig.records.close(record, outcome="call_dropped", report="x.json")
    assert (record.result, record.how_ended) == ("answered", "dropped")


def test_silence_is_how_an_answered_call_ended(tmp_path):
    rig = Rig(tmp_path)
    record = rig.open()
    rig.records.status(record, "dialling", 1)
    rig.records.status(record, "answered", 1)
    rig.records.status(record, "finished", 1, result="answered", detail="silence")
    rig.records.close(record, outcome="call_dropped", report="x.json")
    assert (record.result, record.how_ended) == ("answered", "silence")


@pytest.mark.parametrize("how, result", [("cancelled", "cancelled"), ("fault", "fault")])
def test_closed_from_outside_while_waiting(tmp_path, how, result):
    rig = Rig(tmp_path)
    record = rig.open()
    rig.records.status(record, "dialling", 1)
    rig.records.status(record, "waiting_retry", 1, result="busy")
    rig.records.close(record, how_ended=how)
    assert (record.result, record.how_ended) == (result, how)
    assert [a.result for a in record.attempts] == ["busy"]


def test_an_attempt_under_way_is_closed_with_the_call(tmp_path):
    """FR-004 has no result for an attempt the tester stopped: it never got an answer."""
    rig = Rig(tmp_path)
    cancelled = rig.open()
    rig.records.status(cancelled, "dialling", 1)
    rig.records.close(cancelled, how_ended="cancelled")
    assert cancelled.attempts[0].result == "no_answer" and cancelled.attempts[0].detail == "cancelled"
    broken = rig.open("0b7f6a1e-0000-4000-8000-000000000002")
    rig.records.status(broken, "dialling", 1)
    rig.records.close(broken, how_ended="fault")
    assert broken.attempts[0].result == "fault"


def test_the_tester_hangs_up_during_the_talk(tmp_path):
    rig = Rig(tmp_path)
    record = rig.open()
    rig.records.status(record, "dialling", 1)
    rig.records.status(record, "answered", 1)
    rig.after(10)
    rig.records.close(record, how_ended="cancelled")
    assert (record.result, record.how_ended, record.talk_secs) == ("cancelled", "cancelled", 10)
    assert record.attempts[0].result == "answered"


def test_a_closed_record_keeps_its_result_but_takes_the_late_report(tmp_path):
    """After a Cancel the agent still posts its call-end, with the report of the conversation it was cut off from."""
    rig = Rig(tmp_path)
    record = rig.open()
    rig.records.status(record, "dialling", 1)
    rig.records.status(record, "answered", 1)
    rig.records.close(record, how_ended="cancelled")
    rig.records.status(record, "dialling", 2)
    rig.records.close(record, outcome="ordered")
    assert (record.result, len(record.attempts), record.outcome) == ("cancelled", 1, "no_report")
    rig.records.late_report(CALL, "call_dropped", "x.json")
    (saved,) = rig.saved()
    assert (saved["outcome"], saved["report"], saved["result"]) == ("call_dropped", "x.json", "cancelled")
    rig.records.late_report("someone-else", "ordered", "y.json")  # ignored


def test_a_lost_answered_post_is_made_good_by_the_call_end(tmp_path):
    rig = Rig(tmp_path)
    record = rig.open()
    rig.records.status(record, "dialling", 1)
    rig.records.close(record, outcome="ordered", report="x.json")
    assert (record.result, record.attempts[0].result) == ("answered", "answered")


def test_an_agent_that_ends_without_saying_anything_is_a_fault(tmp_path):
    rig = Rig(tmp_path)
    record = rig.open()
    rig.records.close(record, outcome="no_report")
    assert (record.result, record.how_ended, record.attempts) == ("fault", "fault", [])


def test_records_left_open_are_closed_as_a_fault_at_start_up(tmp_path):
    """US5 scenario 2. Finished records and files that are not records stay as they are."""
    rig = Rig(tmp_path)
    done = rig.open("0b7f6a1e-0000-4000-8000-000000000002")
    rig.records.close(done, how_ended="cancelled")
    left = rig.open()
    rig.records.status(left, "dialling", 1)
    rig.records.status(left, "answered", 1)
    (rig.dir / "junk.json").write_text("{not json", encoding="utf-8")
    rig.after(100)
    again = PhoneRecords(rig.dir, now=lambda: rig.time)
    (open_one,) = again.left_open()
    again.close_left(open_one)
    found = again.find(CALL)
    assert (found["state"], found["result"], found["how_ended"]) == ("finished", "fault", "fault")
    assert found["attempts"][0]["result"] == "answered" and found["talk_secs"] is None  # nobody knows how long
    assert again.find("0b7f6a1e-0000-4000-8000-000000000002")["result"] == "cancelled"
    assert again.left_open() == []


def test_no_address_is_ever_written_and_no_partial_file_is_left(tmp_path):
    rig = Rig(tmp_path)
    rig.records.close(rig.open(), how_ended="fault")
    files = list(rig.dir.iterdir())
    assert [f.name for f in files] == [f"20261216-090000-{CALL}.json"]
    text = files[0].read_text(encoding="utf-8")
    assert "203.0.113.5" not in text and "secret-user" not in text


@pytest.mark.parametrize("call_id", ["", "../x", "*", "0b7f6a1e-0000-4000-8000-00000000000*", "nobody"])
def test_find_takes_only_a_call_id(tmp_path, call_id):
    rig = Rig(tmp_path)
    rig.open()
    assert rig.records.find(call_id) is None


def test_a_record_that_cannot_be_written_never_stops_the_call(tmp_path):
    (tmp_path / "reports").write_text("a file where the folder should be", encoding="utf-8")
    rig = Rig(tmp_path)
    record = rig.open()
    rig.records.status(record, "dialling", 1)
    assert rig.records.current(CALL)["state"] == "open"  # the page still sees the call
