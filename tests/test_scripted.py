"""The scripted scenarios (run_suite.py --scripted) load in Pipecat and each has an expected end state."""

from pathlib import Path

from order_agent.evaltools.suite import load_expected

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = sorted((ROOT / "evals" / "scripted").glob("scripted_*.yaml"))


def test_every_script_loads_as_a_scripted_scenario_with_an_expected_entry():
    from pipecat.evals.scenario import EvalScenarioFile

    expected = load_expected(ROOT / "evals" / "scripted" / "expected.yaml")
    assert len(SCRIPTS) >= 2
    for path in SCRIPTS:
        (scenario,) = list(EvalScenarioFile.load(path))
        assert type(scenario).__name__ == "EvalScriptScenario" and scenario.turns, path.name
        assert path.stem in expected, path.name


def test_scripts_stay_out_of_the_simulated_suite():
    assert not (ROOT / "evals" / "scenarios" / "scripted_happy.yaml").exists()
    assert "scripted_happy" not in load_expected(ROOT / "evals" / "expected.yaml")
