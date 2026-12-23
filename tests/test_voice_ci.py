"""evaltools/voice_ci: what CI does with the approved voiceregress tests (spec 014). No network, no voiceregress."""

import subprocess

import pytest

from order_agent.evaltools import voice_ci
from order_agent.evaltools.voice_ci import Outcome, approved_tests, outcome

APPROVED = "schema_version: 1\nmode: transcript\napproval:\n  by: Saif\n"
AUDIO = "schema_version: 1\nmode: audio\napproval:\n  by: Saif\n  listened: true\n"
DRAFT = "schema_version: 1\nmode: transcript\n"


def test_only_approved_transcript_tests_are_run(tmp_path):
    (tmp_path / "a.yaml").write_text(APPROVED, encoding="utf-8")
    (tmp_path / "b.yml").write_text(APPROVED, encoding="utf-8")
    (tmp_path / "draft.yaml").write_text(DRAFT, encoding="utf-8")
    (tmp_path / "heard.yaml").write_text(AUDIO, encoding="utf-8")  # its clip is not in the repository
    (tmp_path / "notes.txt").write_text(APPROVED, encoding="utf-8")
    assert [p.name for p in approved_tests(tmp_path)] == ["a.yaml", "b.yml"]
    assert approved_tests(tmp_path / "missing") == []


def test_a_broken_file_is_run_so_voiceregress_reports_it(tmp_path):
    (tmp_path / "broken.yaml").write_text("approval: [", encoding="utf-8")
    assert [p.name for p in approved_tests(tmp_path)] == ["broken.yaml"]


@pytest.mark.parametrize(
    ("has_key", "approved", "code", "expected"),
    [
        (False, 3, None, Outcome(0, "notice", "no GOOGLE_API_KEY secret: the 3 approved voice test(s) were not run")),
        (True, 0, None, Outcome(0, "notice", "no approved voice test yet: nothing to run")),
        (True, 2, 0, Outcome(0, "notice", "2 approved voice test(s) passed")),
        (True, 2, 1, Outcome(1, "error", "a voice test failed: an old mistake is back (see the run's output)")),
        (True, 2, 2, Outcome(0, "warning", "voice tests could not run (quota, outage, a key that no longer works or "
                                           "a test not approved): not counted as a failure, see the run's output; the "
                                           "unit job checks that the agent still builds with every tool the tests need")),
    ],
)
def test_the_outcome_of_each_case(has_key, approved, code, expected):
    assert outcome(has_key=has_key, approved=approved, exit_code=code) == expected


def test_any_other_exit_code_is_a_failure():
    assert outcome(has_key=True, approved=1, exit_code=3) == Outcome(
        1, "error", "voiceregress stopped unexpectedly (exit 3); see the run's output")


def test_main_runs_voiceregress_on_the_approved_tests_and_annotates(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "voice-tests").mkdir()
    (tmp_path / "voice-tests" / "a.yaml").write_text(APPROVED, encoding="utf-8")
    seen = []

    def run(command, check):
        seen.append(command)
        return subprocess.CompletedProcess(command, 2)

    assert voice_ci.main(env={"GOOGLE_API_KEY": "k"}, run=run) == 0
    assert seen == [["voiceregress", "run", "voice-tests/a.yaml"]]
    assert capsys.readouterr().out.strip().startswith("::warning::voice tests could not run")


def test_without_the_key_nothing_is_run(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "voice-tests").mkdir()
    (tmp_path / "voice-tests" / "a.yaml").write_text(APPROVED, encoding="utf-8")
    assert voice_ci.main(env={"GOOGLE_API_KEY": ""}, run=lambda *a, **k: pytest.fail("ran")) == 0
    assert capsys.readouterr().out.startswith("::notice::no GOOGLE_API_KEY secret")


# The unit job checks offline what voiceregress would only report as "could not run" (review of 014, I1).
from order_agent.evaltools.voice_ci import missing_for  # noqa: E402


def test_a_test_needs_the_tools_and_arguments_it_checks():
    tools = {"confirm_order": {"quoted_total_pkr", "delivery_minutes"}, "set_fees": {"delivery_fee_pkr"}}
    test = {"expect": [
        {"check": "argument_said", "tool": "confirm_order", "argument": "delivery_minutes"},
        {"check": "tool_called", "tool": "set_fees", "arguments": {"delivery_fee_pkr": 150, "tax_pkr": 0}},
        {"check": "tool_not_called", "tool": "end_call"},
        {"check": "not_said", "pattern": "PKR"},
    ]}
    assert missing_for(test, tools) == ["set_fees has no argument tax_pkr", "the agent has no tool named end_call"]
    assert missing_for({"expect": [{"check": "not_said", "pattern": "x"}]}, {}) == []
