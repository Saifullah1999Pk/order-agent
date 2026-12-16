"""Pinned dependencies (spec 011, research R0): the Pipecat stack stays as it is; the LiveKit packages are pinned."""
import re
import tomllib
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"
_LINE = re.compile(r"^\s*(?P<name>[A-Za-z0-9_.-]+)\s*(?:\[(?P<extras>[^\]]*)\])?\s*(?P<spec>.*)$")


def _requirement(name: str) -> tuple[set[str], str] | None:
    """(extras, version spec) of one dependency in pyproject.toml, or None when it is not listed."""
    for line in tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["dependencies"]:
        match = _LINE.match(line)
        if match and match["name"].lower() == name:
            extras = {e.strip() for e in (match["extras"] or "").split(",") if e.strip()}
            return extras, match["spec"].replace(" ", "")
    return None


def test_pipecat_pin_unchanged():
    assert _requirement("pipecat-ai") == (
        {"google", "openai", "webrtc", "runner", "silero", "whisper", "kokoro", "cli"}, "==1.17.0")


def test_livekit_packages_pinned():
    agents = _requirement("livekit-agents")
    assert agents is not None and agents[1] == "==1.9.1"
    assert {"google", "silero"} <= agents[0]
    assert _requirement("livekit-api") == (set(), "==2.0.1")
