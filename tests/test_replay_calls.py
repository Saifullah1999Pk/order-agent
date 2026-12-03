"""replay_calls.py rebuilds a saved call in its real order and feeds it to the rules engine (synthetic call)."""

import json
from pathlib import Path

import replay_calls

ROOT = Path(__file__).resolve().parent.parent


def _saved_call(results: Path) -> None:
    attempt = results / "20990101-120000" / "happy_path" / "attempt-1"
    attempt.mkdir(parents=True)
    report = {
        "started_at": "2099-01-01T12:00:00",
        "transcript": [
            {"role": "agent", "text": "I'd like two chicken biryani, please.", "at": "2099-01-01T12:00:01"},
            {"role": "restaurant", "text": "1950. 45 minutes.", "at": "2099-01-01T12:00:02"},
        ],
        "tool_events": [
            {"tool": "add_item", "args": {"name": "chicken biryani", "quantity": 2, "unit_price_pkr": "1950", "price_corrected": False}, "ok": False},
            {"tool": "end", "args": {"outcome": "not_ordered", "reason": "over budget"}, "ok": True},
        ],
    }
    (attempt / "20990101-120000.json").write_text(json.dumps(report), encoding="utf-8")
    (attempt / "bot.log").write_text(
        "2099-01-01 12:00:03.000 | DEBUG | x - GoogleLLMService#0 Calling function [add_item:call_1] with arguments {}\n"
        "2099-01-01 12:00:04.000 | DEBUG | x - GoogleLLMService#0 Calling function [end_call:call_2] with arguments {}\n",
        encoding="utf-8",
    )


def test_replay_feeds_lines_and_tools_in_their_real_order(tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)  # briefs are read from evals/briefs
    _saved_call(tmp_path)
    calls = replay_calls.replay(tmp_path)
    steps = calls[str(Path("20990101-120000/happy_path/attempt-1"))]
    assert [s["tool"] for s in steps] == ["add_item", "end"]
    # The restaurant's "1950." was heard before the add (else it would be refused as never said).
    assert "for the whole order" in steps[0]["message"]


def test_a_call_whose_tools_cannot_be_placed_is_skipped(tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    _saved_call(tmp_path)
    log = tmp_path / "20990101-120000" / "happy_path" / "attempt-1" / "bot.log"
    log.write_text(log.read_text(encoding="utf-8").splitlines()[0] + "\n", encoding="utf-8")  # one call missing
    assert replay_calls.replay(tmp_path) == {}
