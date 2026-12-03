"""Swap a scenario's persona and judge LLM configs for another pair of YAML files."""

import dataclasses
from pathlib import Path

import yaml


def _load(path: str | Path) -> dict:
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"{path}: file not found")
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"{path}: not valid YAML ({exc})") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a YAML mapping")
    return data


def load_simulator_config(path: str | Path) -> dict:
    """A persona LLM config file (like evals/simulator.yaml)."""
    return _load(path)


def load_judge_config(path: str | Path) -> dict:
    """The `eval:` block of a judge config file (like evals/judge.yaml)."""
    data = _load(path)
    if not isinstance(data.get("eval"), dict):
        raise ValueError(f"{path}: needs an 'eval:' mapping")
    return data["eval"]


def apply_eval_configs(scenario, simulator_path: str | Path | None, judge_path: str | Path | None):
    """The scenario with its persona (`simulator`) and/or judge replaced from the given files.

    A simulator file is the persona's LLM block (like evals/simulator.yaml). A judge file has an
    `eval:` block (like evals/judge.yaml); only that block is used by this Pipecat version.
    None keeps what the scenario already has.
    """
    changes = {}
    if simulator_path:
        changes["simulator"] = load_simulator_config(simulator_path)
    if judge_path:
        changes["judge"] = load_judge_config(judge_path)
    return dataclasses.replace(scenario, **changes) if changes else scenario


# Audio mode: the simulated restaurant is spoken (local Kokoro TTS) and the bot's audio is transcribed (local Whisper).
AUDIO_USER_SPEECH = {"service": "kokoro", "voice": "af_heart", "sample_rate": 16000}
AUDIO_TRANSCRIBER = {"service": "whisper"}
# Speech synthesis and recognition on the CPU make every turn slower: a 4-turn call took 232 s and another was cut
# at 6 turns by the text-mode 240 s limit (audio runs 20261130-143927, -145227). The turn limit is unchanged.
AUDIO_DURATION_FACTOR = 3


def audio_scenario(scenario):
    """The scenario switched to audio mode, with a duration limit scaled for speech."""
    return dataclasses.replace(
        scenario,
        user_audio=True,
        user_speech=AUDIO_USER_SPEECH,
        bot_audio=True,
        transcriber=AUDIO_TRANSCRIBER,
        max_duration_s=scenario.max_duration_s * AUDIO_DURATION_FACTOR,
    )
