"""Import-boundary checker used by test_architecture.py. Stdlib only."""
import ast
import sys

_THIRD_PARTY_BANNED = (
    "pipecat", "google", "openai", "groq", "ollama", "anthropic", "fastapi", "starlette",
    "uvicorn", "aiohttp", "httpx", "requests", "websockets", "loguru", "dotenv", "livekit",
)

# SC-005: no head reaches the rules engine or matching except through the Controller.
_HEAD_NARROWING = ("order_agent.model.rules", "order_agent.model.matching")

LAYERS = {
    "model": {
        "third_party": {"pydantic", "yaml"},
        "internal": ("order_agent.model",),
        "forbidden": _THIRD_PARTY_BANNED
        + ("order_agent.controller", "order_agent.jobs", "order_agent.heads", "order_agent.evaltools",
                      "order_agent.config"),
    },
    "controller": {
        "third_party": {"loguru"},
        "internal": ("order_agent.model", "order_agent.controller"),
        "forbidden": tuple(m for m in _THIRD_PARTY_BANNED if m != "loguru")
        + ("order_agent.jobs", "order_agent.heads", "order_agent.evaltools", "order_agent.config"),
    },
    "jobs": {
        # A job is pure: text, tool rules and a report over the Model and Controller; no speech stack, no config.
        "third_party": {"loguru", "pydantic"},
        "internal": ("order_agent.model", "order_agent.controller", "order_agent.jobs"),
        "forbidden": tuple(m for m in _THIRD_PARTY_BANNED if m not in ("loguru",))
        + ("order_agent.heads", "order_agent.evaltools", "order_agent.config"),
    },
    "jobs/capabilities": {
        # spec 015 FR-011: reusable business abilities; no channel, speech framework, connector implementation or job.
        "third_party": {"pydantic"},
        "internal": ("order_agent.model", "order_agent.controller.tools", "order_agent.controller.toolspecs",
                     "order_agent.jobs.capabilities"),
        "forbidden": _THIRD_PARTY_BANNED + ("order_agent.heads", "order_agent.evaltools", "order_agent.config"),
    },
    "heads/shared": {
        # Helpers both speech heads use (spec 011): no framework, no web stack.
        "third_party": {"google", "loguru", "numpy"},
        "internal": ("order_agent.model", "order_agent.controller", "order_agent.jobs", "order_agent.config",
                     "order_agent.heads.shared"),
        "forbidden": ("pipecat", "livekit", "fastapi", "starlette", "uvicorn", "order_agent.heads.voice",
                      "order_agent.heads.livekit", "order_agent.heads.http_api", "order_agent.evaltools")
        + _HEAD_NARROWING,
    },
    "heads/livekit": {
        "third_party": {"livekit", "google", "loguru", "numpy", "faster_whisper", "kokoro_onnx", "aiohttp", "dotenv"},
        "internal": ("order_agent.model", "order_agent.controller", "order_agent.jobs", "order_agent.config",
                     "order_agent.heads.shared", "order_agent.heads.livekit"),
        "forbidden": ("pipecat", "fastapi", "starlette", "uvicorn", "order_agent.heads.voice",
                      "order_agent.heads.http_api", "order_agent.evaltools")
        + _HEAD_NARROWING,
    },
    "heads/livekit/phone": {
        # Phone calls (spec 012): who to ring, when to try again and what became of it. They know no job and no rules.
        "third_party": {"livekit", "loguru", "yaml"},
        "internal": ("order_agent.controller", "order_agent.config", "order_agent.heads.livekit"),
        "forbidden": ("pipecat", "google", "fastapi", "starlette", "uvicorn", "order_agent.model", "order_agent.jobs",
                      "order_agent.heads.voice", "order_agent.heads.http_api", "order_agent.evaltools"),
    },
    "heads/voice": {
        # openai: Groq's OpenAI-compatible client for hosted Whisper; numpy: audio samples for local Whisper (2026-12-06)
        "third_party": {"pipecat", "google", "loguru", "dotenv", "openai", "numpy"},
        "internal": ("order_agent.model", "order_agent.controller", "order_agent.jobs", "order_agent.config",
                     "order_agent.heads.shared", "order_agent.heads.voice"),
        "forbidden": ("livekit", "fastapi", "starlette", "uvicorn", "order_agent.heads.http_api",
                      "order_agent.heads.livekit", "order_agent.evaltools")
        + _HEAD_NARROWING,
    },
    "evaltools": {
        # Eval tooling may use any third-party library; it must not reach the Controller or a head.
        "third_party": None,
        "internal": ("order_agent.model", "order_agent.config", "order_agent.evaltools"),
        "forbidden": ("order_agent.controller", "order_agent.heads"),
    },
    "heads/http_api": {
        "third_party": {"fastapi", "starlette", "uvicorn", "pydantic", "loguru"},
        "internal": ("order_agent.model", "order_agent.controller", "order_agent.jobs", "order_agent.config",
                     "order_agent.heads.shared", "order_agent.heads.http_api"),
        "forbidden": ("pipecat", "livekit", "torch", "faster_whisper", "kokoro", "google", "openai", "groq", "ollama",
                      "order_agent.heads.voice", "order_agent.heads.livekit", "order_agent.evaltools")
        + _HEAD_NARROWING,
    },
}


def imported_modules(source: str, package: str) -> set[str]:
    """Dotted names imported anywhere in ``source`` (any depth); relative imports are
    resolved against ``package``. ``from m import n`` yields both ``m`` and ``m.n``."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split(".")
                base = ".".join(parts[: len(parts) - (node.level - 1)])
                module = f"{base}.{node.module}" if node.module else base
            else:
                module = node.module or ""
            found.add(module)
            found.update(f"{module}.{a.name}" for a in node.names if a.name != "*")
    return found


def _under(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(prefix + ".")


def violations(source: str, layer: str, package: str | None = None) -> list[str]:
    rule = LAYERS[layer]
    package = package or "order_agent." + layer.replace("/", ".")
    bad = []
    for name in sorted(imported_modules(source, package)):
        top = name.split(".")[0]
        if any(_under(name, p) for p in rule["forbidden"]):
            bad.append(name)
        elif top == "order_agent":
            if name != "order_agent" and not any(_under(name, p) for p in rule["internal"]):
                bad.append(name)
        elif (top not in sys.stdlib_module_names and rule["third_party"] is not None
              and top not in rule["third_party"]):
            bad.append(name)
    return bad
