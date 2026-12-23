"""What CI does with the approved voiceregress tests (spec 014; run by voice_ci.py in the voice job).

voiceregress replays each approved transcript test against the agent and exits 0 (passed), 1 (a test failed) or 2
(could not run). Only 1 fails the job: a quota or an outage is not a regression. Without the Gemini key, or without an
approved test, nothing runs and the job says why. Audio tests are left out: their clips are not in the repository.
voiceregress is not imported here; it is run as a command.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml

FOLDER = Path("voice-tests")


@dataclass(frozen=True)
class Outcome:
    exit: int
    level: Literal["notice", "warning", "error"]
    message: str


def approved_tests(folder: Path) -> list[Path]:
    """Test files with an approval, transcript tests only. A file that cannot be read is kept: voiceregress says why."""
    found = []
    for path in sorted(p for p in folder.glob("*") if p.suffix in (".yaml", ".yml")) if folder.is_dir() else []:
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (yaml.YAMLError, UnicodeDecodeError):
            found.append(path)
            continue
        if isinstance(data, dict) and data.get("approval") and data.get("mode") != "audio":
            found.append(path)
    return found


def outcome(*, has_key: bool, approved: int, exit_code: int | None) -> Outcome:
    if approved and not has_key:
        return Outcome(0, "notice", f"no GOOGLE_API_KEY secret: the {approved} approved voice test(s) were not run")
    if not approved:
        return Outcome(0, "notice", "no approved voice test yet: nothing to run")
    if exit_code == 0:
        return Outcome(0, "notice", f"{approved} approved voice test(s) passed")
    if exit_code == 2:
        return Outcome(0, "warning", "voice tests could not run (quota, outage or a test not approved): "
                                     "not counted as a failure, see the run's output")
    return Outcome(1, "error", "a voice test failed: an old mistake is back (see the run's output)")


def main(env: Mapping[str, str] = os.environ, run: Callable[..., Any] = subprocess.run,
         folder: Path = FOLDER) -> int:
    tests = approved_tests(folder)
    has_key = bool(env.get("GOOGLE_API_KEY"))
    code = None
    if tests and has_key:
        command: Sequence[str] = ["voiceregress", "run", *(p.as_posix() for p in tests)]
        code = run(list(command), check=False).returncode
    result = outcome(has_key=has_key, approved=len(tests), exit_code=code)
    print(f"::{result.level}::{result.message}")  # a GitHub annotation on the run
    return result.exit
