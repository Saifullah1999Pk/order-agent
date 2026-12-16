"""phone_tests.py incoming (spec 012 T023, SC-003, SC-005): the robot caller's log, our records and reports, and what was
heard, compared. Files only: no call is made and nothing is transcribed."""

import json
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

import phone_tests
from order_agent.config import Settings
from order_agent.evaltools.phone_checks import check_incoming, heard_problems
from order_agent.evaltools.robot_phone.audio import first_word_secs, write_wav

T0 = datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc)
HEARD = ("Hello, you have reached Bundu Khan. How can I help you? The malai boti is 790 rupees. I'm sorry, pizza is not on "
         "our menu. In BBQ we have chicken tikka, chicken tikka boti, mutton seek kebab, beef seek kebab and malai boti. "
         "Thank you for calling Bundu Khan. Goodbye.")
REPORT = {"outcome": "answered", "lookups": [{"item": "malai boti", "price_pkr": "790", "found": True},
                                             {"item": None, "price_pkr": None, "found": False},
                                             {"item": "BBQ", "price_pkr": None, "found": True}]}


def _at(secs):
    return (T0 + timedelta(seconds=secs)).isoformat()


def _entry(case, result, start=0, secs=60, **values):
    talk = secs - 3 if result == "answered" else 0
    return {"case": case, "started_at": _at(start), "ended_at": _at(start + secs), "result": result,
            "code": {"answered": 200, "busy": 486, "refused": 401}.get(result, 0), "reply_secs": 1.0,
            "ended_by": "far_end" if result == "answered" else "", "talk_secs": talk, "turns_heard": 5, "heard_secs": 20,
            "lines_said": [], "sound": f"{case}.wav" if result == "answered" else "", **values}


def _record(result, how_ended, outcome="no_report", start=1, secs=60, report=""):
    answered = _at(start + 2) if result == "answered" else None
    return {"call_id": f"c{start}", "direction": "incoming", "started_at": _at(start), "state": "finished",
            "attempts": [{"number": 1, "started_at": _at(start), "answered_at": answered, "ended_at": _at(start + secs),
                          "result": result, "detail": ""}],
            "result": result, "how_ended": how_ended, "outcome": outcome, "report": report,
            "talk_secs": secs - 3 if answered else 0}


GOOD = (
    [_entry("ask", "answered"), _entry("wrong-password", "refused", 70, 1), _entry("ask", "answered", 80),
     _entry("busy", "busy", 90, 2), _entry("hang-up", "answered", 150, 20, ended_by="robot"),
     _entry("silent", "answered", 180, 140)],
    [_record("answered", "completed", "answered", report="ask.json"),
     _record("answered", "completed", "answered", 81, report="ask.json"), _record("busy", "not_answered", start=91, secs=0),
     _record("answered", "dropped", "call_dropped", 151, 20, "drop.json"),
     _record("answered", "silence", "call_dropped", 181, 140, "drop.json")],
)
REPORTS = {"ask.json": REPORT, "drop.json": {"outcome": "call_dropped", "lookups": []}}


def _check(log, records, heard=HEARD, silent=1.2):
    return check_incoming(log, records, REPORTS.get, lambda _sound: heard, lambda _sound: silent)


def test_a_run_that_went_as_it_must():
    assert [problems for _, problems in _check(*GOOD)] == [[]] * 6


@pytest.mark.parametrize("change, says", [
    (lambda log, records: records.pop(1), "records"),  # a call without a record
    (lambda log, records: records.append(_record("busy", "not_answered", start=200, secs=0)), "records"),
    (lambda log, records: log[1].update(result="answered", code=200), "wrong-password"),
    (lambda log, records: log[3].update(reply_secs=9.0), "busy"),
    (lambda log, records: log[3].update(result="answered"), "busy"),
    (lambda log, records: log[0].update(ended_by="limit"), "ask"),
    (lambda log, records: records[0].update(state="open"), "ask"),
    (lambda log, records: records[0].update(talk_secs=5), "ask"),
    (lambda log, records: records[4].update(how_ended="completed"), "silent"),
])
def test_anything_else_fails(change, says):
    log, records = json.loads(json.dumps(GOOD))
    change(log, records)
    bad = [(case, problems) for case, problems in _check(log, records) if problems]
    assert bad and (says == "records" and "record" in str(bad) or bad[0][0] == says)


def test_the_answers_are_checked_in_the_report_and_by_ear():
    assert heard_problems(HEARD) == []
    assert heard_problems(HEARD.replace("790", "seven hundred and ninety")) == []
    assert heard_problems(HEARD.replace("790", "970")) and heard_problems(HEARD.replace("not on our menu", "900 rupees"))
    assert heard_problems(HEARD.replace("mutton", "")) and heard_problems(HEARD.replace("Goodbye", ""))
    assert heard_problems(HEARD.replace("reached", ""))
    wrong = {**REPORT, "lookups": REPORT["lookups"][1:]}
    (_, problems), *_ = check_incoming(GOOD[0][:1], GOOD[1][:1], lambda _name: wrong, lambda _sound: HEARD, lambda _sound: 1.0)
    assert problems


def _files(tmp_path, log, records):
    (tmp_path / "reports" / "phone").mkdir(parents=True)
    for number, record in enumerate([*records, _record("busy", "not_answered", start=-5000, secs=0),
                                     {**_record("answered", "completed"), "direction": "outgoing"}]):
        (tmp_path / "reports" / "phone" / f"{number}.json").write_text(json.dumps(record), encoding="utf-8")
    for name, report in REPORTS.items():
        (tmp_path / "reports" / name).write_text(json.dumps(report), encoding="utf-8")
    (tmp_path / "caller.jsonl").write_text("\n".join(json.dumps(e) for e in log), encoding="utf-8")
    (tmp_path / "heard").mkdir()
    for entry in log:
        if entry["sound"]:
            write_wav(tmp_path / "heard" / entry["sound"], np.full(8000, 5000, np.int16))


def test_the_command_reads_the_log_the_records_of_that_time_and_the_sound(tmp_path, monkeypatch, capsys):
    _files(tmp_path, *GOOD)
    listened = []
    monkeypatch.setattr(phone_tests, "listener", lambda _settings: lambda path: listened.append(path.name) or HEARD)
    argv = ["incoming", "--robot-log", str(tmp_path / "caller.jsonl"), "--sound", str(tmp_path / "heard")]
    settings = Settings(reports_dir=tmp_path / "reports")
    assert phone_tests.main(argv, settings=settings, sleep=lambda _s: None) == 0
    out = capsys.readouterr().out
    assert "6 of 6" in out and "minutes" in out and listened == ["ask.wav", "ask.wav"]
    (tmp_path / "heard" / "ask.wav").unlink()
    assert phone_tests.main(argv, settings=settings, sleep=lambda _s: None) == 1
    assert "FAIL" in capsys.readouterr().out


def test_listening_gives_the_recogniser_16k_samples(tmp_path, monkeypatch):
    import numpy as np

    from order_agent.evaltools.robot_phone.audio import write_wav
    from order_agent.heads.livekit import local_stt

    given = []

    class Model:
        def transcribe(self, samples, **_options):
            given.append(samples)
            return iter([type("S", (), {"text": " Hello"}), type("S", (), {"text": " there."})]), None

    monkeypatch.setattr(local_stt, "load_whisper_model", lambda _name: Model())
    write_wav(tmp_path / "x.wav", np.full(800, 16384, np.int16))
    assert phone_tests.listener(Settings())(tmp_path / "x.wav") == "Hello there."
    assert len(given[0]) == 1600 and given[0].dtype == np.float32 and given[0][100] == 0.5


@pytest.mark.parametrize("silent, good", [(2.4, True), (2.6, False), (None, False)])
def test_the_greeting_must_come_soon_after_the_pickup(silent, good):
    """Review I1: the live callers heard up to 7.5 s of silence."""
    problems = dict(_check([GOOD[0][0]], [GOOD[1][0]], silent=silent))["ask"]
    assert (problems == []) is good, problems


def test_the_first_word_in_a_recording():
    quiet, click, speech = np.zeros(8000, np.int16), np.full(160, 9000, np.int16), np.full(4000, 4000, np.int16)
    assert first_word_secs(np.concatenate([quiet, speech])) == pytest.approx(1.0)
    assert first_word_secs(np.concatenate([quiet, click, quiet, speech])) == pytest.approx(2.02)  # a click is no word
    assert first_word_secs(quiet) is None
