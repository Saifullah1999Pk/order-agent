"""phone_tests.py and its checks (spec 012 T013, SC-001, SC-002, SC-005, SC-008): fake web app, no call is made."""

import json
from types import SimpleNamespace

import pytest

import phone_tests
from order_agent.config import Settings
from order_agent.evaltools.phone_checks import check_call, compare_with_robot, expectations, plan, sip_minutes
from order_agent.heads.livekit.phone.phones import load_phones

T = "2026-12-16T09:{:02d}:{:02d}+00:00"


def _attempt(result, start=0, secs=20, talk=0):
    def at(s):
        return T.format(s // 60, s % 60)

    return {"number": 1, "started_at": at(start), "answered_at": at(start + secs - talk) if talk else None,
            "ended_at": at(start + secs), "result": result, "detail": ""}


def _record(*attempts, result, how_ended, outcome="no_report", report=""):
    return {"call_id": "c", "state": "finished", "attempts": list(attempts), "result": result, "how_ended": how_ended,
            "outcome": outcome, "report": report, "talk_secs": 60 if outcome == "ordered" else 0}


ORDERED = _record(_attempt("answered", 0, 70, 60), result="answered", how_ended="completed", outcome="ordered", report="r.json")
REPORT = {"outcome": "ordered", "quoted_total_pkr": "1850", "cart_total_pkr": "1850",
          "items": [{"name": "half chicken karahi", "quantity": 1}], "transcript": [{"role": "agent", "text": "Hi"}]}


def test_the_whole_set_has_five_orders_and_every_failed_case_three_times():
    calls = plan()
    assert sum(1 for c in calls if c.startswith("order-")) == 5 and len({c for c in calls if c.startswith("order-")}) == 2
    for case in ("busy", "no-answer", "declined", "voicemail", "hang-up", "unreachable"):
        assert calls.count(case) == 3, case
    assert "busy-once" in calls
    assert plan(["busy"], repeat=2) == ["busy", "busy"]
    with pytest.raises(ValueError):
        plan(["nope"])


def test_a_correct_order_passes_and_a_wrong_one_does_not():
    expected = expectations(attempts=3)["order-karahi"]
    assert check_call(expected, ORDERED, REPORT) == []
    assert any("1850" in p for p in check_call(expected, ORDERED, {**REPORT, "quoted_total_pkr": "1900"}))
    assert check_call(expected, ORDERED, None)  # no report
    assert check_call(expected, ORDERED, {**REPORT, "items": [{"name": "half chicken karahi", "quantity": 2}]})
    assert check_call(expected, {**ORDERED, "outcome": "not_ordered"}, {**REPORT, "outcome": "not_ordered"})
    assert check_call(expected, None, None) == ["there is no record of the call"]


def test_failed_calls_need_the_right_result_and_number_of_attempts():
    table = expectations(attempts=3)
    three = _record(*(_attempt("busy", s) for s in (0, 50, 100)), result="busy", how_ended="not_answered")
    assert check_call(table["busy"], three, None) == []
    assert check_call(table["busy"], {**three, "attempts": three["attempts"][:2]}, None)
    assert check_call(table["no-answer"], three, None)
    assert check_call(table["unreachable"],
                      _record(*(_attempt("no_answer"),) * 3, result="no_answer", how_ended="not_answered"), None) == []
    assert check_call(expectations(attempts=2)["busy"], {**three, "attempts": three["attempts"][:2]}, None) == []
    assert check_call(table["declined"], _record(_attempt("declined"), result="declined", how_ended="not_answered"), None) == []
    open_one = {**three, "state": "open"}
    assert check_call(table["busy"], open_one, None)


def test_a_voicemail_call_must_have_said_nothing():
    expected = expectations(attempts=3)["voicemail"]
    record = _record(_attempt("voicemail", 0, 15, 8), result="voicemail", how_ended="voicemail", outcome="call_dropped",
                     report="r.json")
    silent = {"outcome": "call_dropped", "quoted_total_pkr": None, "items": [], "transcript": [{"role": "restaurant", "text": "x"}]}
    assert check_call(expected, record, silent) == []
    assert check_call(expected, record, {**silent, "transcript": [{"role": "agent", "text": "My address is"}]})


def _entry(case, result, ended_by="", talk=0, heard=0.0):
    return {"case": case, "result": result, "ended_by": ended_by, "talk_secs": talk, "heard_secs": heard}


def test_our_records_agree_with_the_robots_own_log():
    busy = _record(_attempt("busy"), _attempt("busy"), result="busy", how_ended="not_answered")
    nobody = _record(_attempt("no_answer"), result="no_answer", how_ended="not_answered")
    calls = [("order-karahi", ORDERED), ("busy", busy), ("unreachable", nobody), ("no-answer", nobody)]
    log = [_entry("order-karahi", "answered", "far_end", 61, 20), _entry("busy", "busy"), _entry("busy", "busy"),
           _entry("no-answer", "cancelled")]
    assert compare_with_robot(calls, log) == []
    assert compare_with_robot(calls, log[:-1])  # a call the robot never saw
    assert compare_with_robot(calls, log + [_entry("busy", "busy")])  # a call we have no record of
    assert compare_with_robot(calls, [_entry("order-karahi", "answered", "far_end", 30, 20), *log[1:]])  # talk time
    assert compare_with_robot(calls, [_entry("order-karahi", "busy"), *log[1:]])


def test_the_robot_proves_that_nothing_was_said_to_a_voicemail():
    record = _record(_attempt("voicemail"), result="voicemail", how_ended="voicemail", outcome="call_dropped")
    assert compare_with_robot([("voicemail", record)], [_entry("voicemail", "answered", "far_end", 0, 0.0)]) == []
    assert compare_with_robot([("voicemail", record)], [_entry("voicemail", "answered", "far_end", 0, 2.0)])


def test_minutes_count_every_attempt_and_at_least_ten_seconds():
    record = _record(_attempt("busy", 0, 1), _attempt("answered", 40, 110, 100), result="answered", how_ended="completed")
    assert sip_minutes([record]) == pytest.approx((10 + 110) / 60)


def test_minutes_of_a_damaged_record_do_not_stop_the_run():
    lost = {**_attempt("no_answer"), "ended_at": None, "result": ""}
    assert sip_minutes([_record(lost, result="no_answer", how_ended="not_answered")]) == pytest.approx(10 / 60)


# --- phone_tests.py


def test_the_phones_file_has_one_phone_per_case(tmp_path):
    out = tmp_path / "phones.robot.yaml"
    phone_tests.main(["phones", "--robot", "203.0.113.5:5070", "--out", str(out)])
    phones = {p.id: p for p in load_phones(out)}
    assert (phones["robot-busy"].user, phones["robot-busy"].host) == ("robot-busy", "203.0.113.5:5070")
    assert phones["robot-unreachable"].host != "203.0.113.5:5070"
    assert {f"robot-{case}" for case in expectations(attempts=3)} | {"robot-staff"} == set(phones)
    assert (phones["robot-staff"].user, phones["robot-staff"].purpose) == ("robot-staff", "staff")


def test_the_staff_phone_plays_the_case_it_is_told_to(tmp_path):
    out = tmp_path / "phones.robot.yaml"
    phone_tests.main(["phones", "--robot", "203.0.113.5", "--staff", "staff-busy", "--out", str(out)])
    assert next(p for p in load_phones(out) if p.purpose == "staff").user == "robot-staff-busy"
    phone_tests.main(["phones", "--robot", "203.0.113.5", "--staff", "none", "--out", str(out)])
    assert not [p for p in load_phones(out) if p.purpose == "staff"]


class FakeApp:
    """The web app as phone_tests.py sees it: each call goes through its views, and its record is on disk."""

    def __init__(self, reports, records, phones=True) -> None:
        self.reports, self.records = reports, list(records)
        self.phones = [{"id": f"robot-{c}", "name": c} for c in expectations(attempts=3)] if phones else []
        self.requests, self.count = [], 0

    def __call__(self, method, path, body=None):
        if path == "/api/livekit/jobs":
            return 200, [{"job_id": "restaurant_order", "choices": [{"id": "bundu_khan"}], "phones": self.phones,
                          "defaults": {"bundu_khan": {"what": "Dinner", "budget_pkr": "3000", "avoid": [], "deliver_by": "22:00"}}}]
        if method == "POST":
            self.requests.append(body)
            self.count += 1
            call_id, record = f"id-{self.count}", self.records.pop(0)
            (self.reports / "phone").mkdir(parents=True, exist_ok=True)
            (self.reports / "phone" / f"20261216-{self.count}-{call_id}.json").write_text(json.dumps(record), encoding="utf-8")
            self.views = [{"step": "ringing", "attempt": 1}, {"step": "finished", "attempt": 1}]
            return 200, {"call_id": call_id}
        return 200, self.views.pop(0)


def _run(tmp_path, app, *argv, name="order-agent-test"):
    (tmp_path / "r.json").write_text(json.dumps(REPORT), encoding="utf-8")
    settings = Settings(reports_dir=tmp_path, livekit_name=name)
    return phone_tests.main(["run", *argv], settings=settings, request=app, sleep=lambda _s: None)


def test_a_run_calls_each_case_and_passes(tmp_path, capsys):
    declined = _record(_attempt("declined"), result="declined", how_ended="not_answered")
    app = FakeApp(tmp_path, [ORDERED, declined])
    log = tmp_path / "robot.jsonl"
    log.write_text("\n".join(json.dumps(e) for e in (_entry("order-karahi", "answered", "far_end", 60, 9),
                                                     _entry("declined", "declined"))), encoding="utf-8")
    assert _run(tmp_path, app, "--only", "order-karahi,declined", "--repeat", "1", "--robot-log", str(log)) == 0
    assert [r["phone_id"] for r in app.requests] == ["robot-order-karahi", "robot-declined"]
    assert app.requests[0]["fields"]["deliver_by"] == "23:59" and app.requests[0]["fields"]["budget_pkr"] == "3000"
    out = capsys.readouterr().out
    assert "2 of 2" in out and "minutes" in out and "agree" in out


def test_a_wrong_result_fails_the_run(tmp_path, capsys):
    busy = _record(_attempt("busy"), result="busy", how_ended="not_answered")
    assert _run(tmp_path, FakeApp(tmp_path, [busy]), "--only", "declined", "--repeat", "1") == 1
    assert "0 of 1" in capsys.readouterr().out


def test_never_against_the_live_agent_or_an_app_without_robot_phones(tmp_path):
    """FR-014."""
    app = FakeApp(tmp_path, [])
    with pytest.raises(SystemExit, match="ORDER_AGENT_LIVEKIT_NAME"):
        _run(tmp_path, app, "--only", "busy", name="order-agent")
    with pytest.raises(SystemExit, match="robot-busy"):
        _run(tmp_path, FakeApp(tmp_path, [], phones=False), "--only", "busy")
    with pytest.raises(SystemExit, match="this machine"):
        _run(tmp_path, app, "--only", "busy", "--web", "https://example.com")
    assert app.requests == []


def test_the_run_stops_at_the_minutes_limit(tmp_path, capsys):
    long = _record(_attempt("declined", 0, 120), result="declined", how_ended="not_answered")
    app = FakeApp(tmp_path, [long] * 3)
    assert _run(tmp_path, app, "--only", "declined", "--repeat", "3", "--max-minutes", "3") == 1
    assert len(app.requests) == 2 and "stopped" in capsys.readouterr().out


def test_voices_are_made_once_for_every_line(tmp_path):
    import numpy as np

    from order_agent.evaltools.robot_phone.audio import read_wav
    from order_agent.evaltools.robot_phone.scripts import all_lines, voice_file

    made = []

    def create(text, voice):
        made.append(text)
        return np.full(2400, 0.5, np.float32), 24000

    for _ in range(2):
        phone_tests.make_voices(tmp_path, SimpleNamespace(create=create))
    assert made == all_lines()
    assert len(read_wav(voice_file(tmp_path, made[0]))) == 800
