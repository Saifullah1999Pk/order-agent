"""run_suite can swap the persona and judge configs; the committed defaults stay unchanged."""

from pathlib import Path

from pipecat.evals.scenario import EvalScenarioFile
from pipecat.services.ollama.llm import OLLamaLLMService
from pipecat.evals.services import llm_service_from_config, classifier_from_config

from order_agent.evaltools.eval_config import apply_eval_configs

ROOT = Path(__file__).parent.parent
SCENARIO = ROOT / "evals" / "scenarios" / "happy_path.yaml"


def load():
    return list(EvalScenarioFile.load(SCENARIO))[0]


def test_defaults_untouched_without_overrides():
    s = apply_eval_configs(load(), None, None)
    # hybrid default: local Ollama persona, Groq judge (the bot is configured separately, Gemini by default)
    assert s.simulator["service"] == "ollama"
    assert s.simulator["model"] == "qwen3:8b"
    assert s.judge["factory"] == "order_agent.eval_llm.groq_classifier"


def test_ollama_override_replaces_persona_and_judge():
    s = apply_eval_configs(load(), ROOT / "evals" / "simulator.yaml", ROOT / "evals" / "judge-ollama.yaml")
    assert s.simulator["service"] == "ollama"
    assert s.simulator["model"] == "qwen3:8b"
    assert s.simulator["extra"] == {"reasoning_effort": "none"}
    assert s.judge["model"] == "qwen3:8b"
    persona = llm_service_from_config(s.simulator, where="simulator")
    assert isinstance(persona, OLLamaLLMService)
    assert persona._settings.model == "qwen3:8b"
    assert persona._settings.extra == {"reasoning_effort": "none"}
    assert classifier_from_config(s.judge, where="judge.eval") is not None


def test_override_only_one_side():
    s = apply_eval_configs(load(), ROOT / "evals" / "simulator.yaml", None)
    assert s.simulator["service"] == "ollama"
    assert s.judge["factory"] == "order_agent.eval_llm.groq_classifier"


def test_run_suite_has_selection_flags():
    import run_suite

    args = run_suite.build_parser().parse_args(["--simulator", "a.yaml", "--judge", "b.yaml"])
    assert (args.simulator, args.judge) == ("a.yaml", "b.yaml")
    args = run_suite.build_parser().parse_args([])
    assert (args.simulator, args.judge) == (None, None)


def test_ollama_classifier_has_long_timeout_and_thinking_off():
    from pipecat.classifiers.llm.classifier import LLMClassifier

    from order_agent.evaltools.eval_llm import ollama_classifier

    c = ollama_classifier({"model": "qwen3:8b", "timeout_s": 300})
    assert isinstance(c, LLMClassifier)
    assert c._timeout == 300
    assert isinstance(c._llm, OLLamaLLMService)
    assert c._llm._settings.model == "qwen3:8b"
    assert c._llm._settings.extra == {"reasoning_effort": "none"}
    assert ollama_classifier({})._timeout == 300  # default must outlast the queue of parallel questions


def test_judge_ollama_yaml_uses_that_factory():
    s = apply_eval_configs(load(), None, ROOT / "evals" / "judge-ollama.yaml")
    assert s.judge["factory"] == "order_agent.eval_llm.ollama_classifier"


def test_gemini_and_groq_persona_configs_build_services():
    from pipecat.services.google.llm import GoogleLLMService
    from pipecat.services.groq.llm import GroqLLMService

    g = apply_eval_configs(load(), ROOT / "evals" / "simulator-gemini.yaml", None).simulator
    assert g["factory"] == "order_agent.eval_llm.gemini_native_llm"
    assert g["model"] == "gemini-3.5-flash-lite"
    r = apply_eval_configs(load(), ROOT / "evals" / "simulator-groq.yaml", None).simulator
    assert r["factory"] == "order_agent.eval_llm.groq_llm"
    assert r["model"] == "openai/gpt-oss-120b"
    assert not (ROOT / "evals" / "simulator-ollama.yaml").exists()


def test_default_ollama_persona_keeps_reasoning_effort_none():
    assert load().simulator["extra"] == {"reasoning_effort": "none"}


def test_committed_default_judge_is_throttled_groq(monkeypatch):
    from pipecat.services.groq.llm import GroqLLMService

    from order_agent.evaltools.eval_llm import ThrottledOpenAILLMService

    monkeypatch.setenv("GROQ_API_KEY", "groq-test")
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    j = apply_eval_configs(load(), None, None).judge  # Pipecat reads only the eval block
    assert j["factory"] == "order_agent.eval_llm.groq_classifier"
    assert j["model"] == "openai/gpt-oss-120b"
    assert (j["max_concurrency"], j["min_interval_s"], j["max_retries"], j["retry_base_s"]) == (1, 30, 3, 15)
    assert j["timeout_s"] == 600
    clf = classifier_from_config(j, where="judge.eval")
    assert clf._timeout == 600
    # Pipecat's judge uses classifier.llm as the explainer, so it shares this throttled service
    assert isinstance(clf.llm, ThrottledOpenAILLMService)
    assert isinstance(clf.llm, GroqLLMService)


def _happy_path():
    return list(EvalScenarioFile.load(Path(__file__).parent.parent / "evals" / "scenarios" / "happy_path.yaml"))[0]


def test_audio_scenario_switches_on_speech_and_gives_more_time():
    """Audio runs 20261130-143927 (a 4-turn call took 232 s) and -145227 (cut at 6 turns by the 240 s limit): the
    duration limit was set for text mode; speech synthesis and recognition on the CPU make every turn slower."""
    from order_agent.evaltools.eval_config import AUDIO_DURATION_FACTOR, AUDIO_TRANSCRIBER, AUDIO_USER_SPEECH, audio_scenario

    text = _happy_path()
    audio = audio_scenario(text)
    assert audio.user_audio is True and audio.bot_audio is True
    assert audio.user_speech == AUDIO_USER_SPEECH and audio.transcriber == AUDIO_TRANSCRIBER
    assert audio.max_duration_s == text.max_duration_s * AUDIO_DURATION_FACTOR
    assert AUDIO_DURATION_FACTOR == 3
    assert audio.max_turns == text.max_turns  # a real loop is still stopped by the turn limit


def test_run_suite_uses_audio_scenario():
    import inspect

    import run_suite

    assert "audio_scenario(scenario)" in inspect.getsource(run_suite.run_eval)
