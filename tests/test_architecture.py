"""Layer boundary tests (contracts/boundaries.md).

Assumes the project is installed in the venv (``uv run`` does an editable install),
which the later ``python -I`` subprocess tests rely on.
"""
from pathlib import Path

import pytest

from architecture import LAYERS, _under, imported_modules, violations

ROOT = Path(__file__).resolve().parent.parent / "order_agent"

# The one allowed flat module besides __init__.py and config.py: evals/*.yaml name factories as
# order_agent.eval_llm.*, so it stays as a re-export-only compat module (FR-010, analysis F1).
COMPAT_MODULES = {"eval_llm"}


def _layer_files():
    for layer in LAYERS:
        base = ROOT / layer
        if not base.is_dir():  # a new layer (spec 011) is checked once its directory exists
            continue
        inner = [ROOT / other for other in LAYERS if other.startswith(layer + "/")]
        for path in sorted(base.rglob("*.py")):
            if any(folder in path.parents for folder in inner):
                continue  # a layer inside this one has its own, narrower rules (heads/livekit/phone)
            yield pytest.param(layer, path, id=str(path.relative_to(ROOT)).replace("\\", "/"))


def test_imported_modules_resolves_relative_and_lazy_imports():
    src = "def f():\n    from . import x\nimport a.b\nfrom c import d"
    assert imported_modules(src, "order_agent.model") == {
        "order_agent.model", "order_agent.model.x", "a.b", "c", "c.d",
    }


@pytest.mark.parametrize(
    "src",
    [
        "import pipecat",
        "def f():\n    import google.genai",
        "from order_agent.controller import x",
        "from pipecat.services.google.llm import X",
        "import loguru",
        "import requests",
        "from order_agent import config",
    ],
)
def test_checker_catches_forbidden_model_imports(src):
    assert violations(src, "model") != []


def test_checker_catches_relative_import_resolving_outside_layer():
    assert violations("from . import x", "model", package="order_agent") != []
    assert violations("from .. import controller", "model", package="order_agent.model") != []


def test_checker_accepts_clean_model_snippet():
    src = (
        "import re\nfrom decimal import Decimal\nimport yaml\nfrom pydantic import BaseModel\n"
        "from order_agent.model.brief import OrderBrief\nfrom . import brief\nfrom __future__ import annotations\n"
    )
    assert violations(src, "model") == []


@pytest.mark.parametrize("layer,path", list(_layer_files()))
def test_real_tree_has_no_violations(layer, path):
    package = ".".join(("order_agent",) + path.relative_to(ROOT).parts[:-1])
    assert violations(path.read_text(encoding="utf-8"), layer, package=package) == []


def unclassified_modules(rel_paths):
    """Posix paths (relative to order_agent/) that no layer, flat allowance or compat module covers."""
    out = []
    for rel in rel_paths:
        parts = rel.split("/")
        if len(parts) == 1:
            if rel in ("__init__.py", "config.py") or rel[:-3] in COMPAT_MODULES:
                continue
        elif rel == "heads/__init__.py" or any(rel.startswith(layer + "/") for layer in LAYERS):
            continue
        out.append(rel)
    return out


def test_unclassified_modules_flags_nested_and_unknown_paths():
    assert unclassified_modules(["heads/sms/x.py", "utils/x.py", "stray.py"]) == [
        "heads/sms/x.py", "utils/x.py", "stray.py",
    ]
    assert unclassified_modules(
        ["__init__.py", "config.py", "eval_llm.py", "heads/__init__.py", "heads/voice/bot.py", "model/rules.py"]
    ) == []


def test_every_module_is_classified():
    rels = [p.relative_to(ROOT).as_posix() for p in sorted(ROOT.rglob("*.py"))]
    assert unclassified_modules(rels) == []


@pytest.mark.parametrize(
    "src",
    [
        "import pipecat",
        "from fastapi import FastAPI",
        "from order_agent.heads.voice import x",
        "from order_agent.config import Settings",
        "from order_agent.evaltools import x",
    ],
)
def test_checker_catches_forbidden_controller_imports(src):
    assert violations(src, "controller") != []


def test_checker_accepts_clean_controller_snippet():
    src = "from loguru import logger\nfrom order_agent.model.brief import OrderBrief\n"
    assert violations(src, "controller") == []


@pytest.mark.parametrize(
    "src",
    [
        "from fastapi import FastAPI",
        "from order_agent.heads.http_api import x",
        "from order_agent.evaltools import x",
        "from order_agent.model.rules import OrderSession",
        "from order_agent.model.matching import match_line",
        "from order_agent.model import rules",
    ],
)
def test_checker_catches_forbidden_voice_head_imports(src):
    assert violations(src, "heads/voice", package="order_agent.heads.voice") != []


def test_checker_accepts_clean_voice_head_snippet():
    src = (
        "import pipecat\nfrom order_agent.controller import CallController\n"
        "from order_agent.config import Settings\nfrom order_agent.model.brief import OrderBrief\n"
    )
    assert violations(src, "heads/voice", package="order_agent.heads.voice") == []


def test_legacy_tools_module_gone():
    assert not (ROOT / "tools.py").exists()


@pytest.mark.parametrize(
    "src",
    [
        "from order_agent.controller import x",
        "from order_agent.heads.voice import x",
    ],
)
def test_checker_catches_forbidden_evaltools_imports(src):
    assert violations(src, "evaltools", package="order_agent.evaltools") != []


def test_checker_accepts_clean_evaltools_snippet():
    src = "import pipecat\nimport yaml\nfrom order_agent.model.report import CallReport\n"
    assert violations(src, "evaltools", package="order_agent.evaltools") == []


REPO = ROOT.parent
LEGACY_SHIMS = ("brief", "matching", "rules", "report", "prompt", "call", "llm_factory")


def test_no_imports_of_legacy_shims():
    """T051: nothing imports order_agent.{brief,matching,rules,report,prompt,call,llm_factory}."""
    shim_paths = {ROOT / f"{name}.py" for name in LEGACY_SHIMS}
    banned = {f"order_agent.{name}" for name in LEGACY_SHIMS}
    sources = [*REPO.glob("*.py"), *ROOT.rglob("*.py"), *(REPO / "tests").glob("*.py"), *(REPO / "evals").rglob("*.py")]
    offenders = []
    for path in sorted(set(sources)):
        if path in shim_paths or path == Path(__file__):
            continue
        package = ".".join(("order_agent",) + path.relative_to(ROOT).parts[:-1]) if ROOT in path.parents else ""
        for name in imported_modules(path.read_text(encoding="utf-8"), package):
            if any(_under(name, b) for b in banned):
                offenders.append(f"{path.relative_to(REPO)}: {name}")
    assert offenders == []


NEW_LAYERS: set[str] = set()  # spec 011: new layers wait here until their directory exists (jobs/ arrived in T010, heads/livekit in T024)


def test_new_layers_list_shrinks_as_directories_arrive():
    """Once a listed layer's directory exists, remove it from NEW_LAYERS so the existence check covers it."""
    arrived = sorted(layer for layer in NEW_LAYERS if (ROOT / layer).is_dir())
    assert arrived == [], f"remove from NEW_LAYERS (now checked as existing layers): {arrived}"


def test_layer_directories_exist():
    for layer in LAYERS.keys() - NEW_LAYERS:
        assert (ROOT / layer).is_dir(), layer


def test_compat_eval_llm_is_reexports_only():
    import ast

    tree = ast.parse((ROOT / "eval_llm.py").read_text(encoding="utf-8"))
    names = None
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue  # module docstring
        if isinstance(node, ast.ImportFrom):
            assert node.module == "order_agent.evaltools.eval_llm"
        elif isinstance(node, ast.Assign) and [t.id for t in node.targets] == ["__all__"]:
            names = [e.value for e in node.value.elts]
        else:
            raise AssertionError(f"compat module may only re-export, found {type(node).__name__}")
    imported = {a.name for n in tree.body if isinstance(n, ast.ImportFrom) for a in n.names}
    assert names is not None and set(names) == imported
    assert set(names) == {
        "gemini_llm", "gemini_classifier", "gemini_native_llm", "groq_llm", "groq_classifier",
        "ollama_classifier", "ThrottledOpenAILLMService", "ThrottledGroqLLMService",
    }


def test_runtime_import_graph():
    """contracts/boundaries.md item 4: importing Model and Controller loads no speech or web stack."""
    import json
    import subprocess
    import sys

    code = (
        "import sys, json, os, pkgutil\n"
        "import order_agent.model, order_agent.controller\n"
        "import importlib\n"
        "for pkg in (order_agent.model, order_agent.controller):\n"
        "    for m in pkgutil.iter_modules(pkg.__path__):\n"
        "        importlib.import_module(pkg.__name__ + '.' + m.name)\n"
        "banned = ('pipecat', 'fastapi', 'starlette', 'uvicorn', 'google', 'openai', 'torch', 'livekit')\n"
        "if os.path.isdir(os.path.join(os.path.dirname(order_agent.__file__), 'jobs')):\n"  # NEW_LAYERS guard
        "    banned += ('order_agent.jobs',)\n"
        "print(json.dumps(sorted(m for m in sys.modules\n"
        "                        if any(m == b or m.startswith(b + '.') for b in banned))))\n"
    )
    result = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True)
    assert json.loads(result.stdout.strip().splitlines()[-1]) == []


# --- spec 011: the jobs, heads/shared and heads/livekit layers ---


@pytest.mark.parametrize(
    "src",
    [
        "import pipecat",
        "import livekit",
        "from order_agent.heads.voice import x",
        "from order_agent.heads.shared import x",
        "from order_agent.config import Settings",
    ],
)
def test_checker_catches_forbidden_jobs_imports(src):
    assert violations(src, "jobs", package="order_agent.jobs") != []


def test_checker_accepts_clean_jobs_snippet():
    src = (
        "from loguru import logger\nfrom pydantic import BaseModel\n"
        "from order_agent.model.brief import OrderBrief\nfrom order_agent.controller import CallController\n"
        "from order_agent.jobs.restaurant import x\n"
    )
    assert violations(src, "jobs", package="order_agent.jobs") == []


@pytest.mark.parametrize(
    "src",
    [
        "import pipecat",
        "import livekit",
        "from fastapi import FastAPI",
        "from order_agent.heads.voice import x",
    ],
)
def test_checker_catches_forbidden_shared_head_imports(src):
    assert violations(src, "heads/shared", package="order_agent.heads.shared") != []


@pytest.mark.parametrize(
    "src",
    [
        "import pipecat",
        "from fastapi import FastAPI",
        "from starlette.requests import Request",
        "from order_agent.heads.voice import x",
        "from order_agent.heads.http_api import x",
        "from order_agent.model.rules import OrderSession",
    ],
)
def test_checker_catches_forbidden_livekit_head_imports(src):
    assert violations(src, "heads/livekit", package="order_agent.heads.livekit") != []


@pytest.mark.parametrize("src", ["from order_agent.jobs.registry import JobRegistry", "import pipecat",
                                 "from order_agent.model.report import CallReport",
                                 "from order_agent.evaltools import robot_phone"])
def test_checker_catches_forbidden_phone_imports(src):
    """Spec 012: the phone code serves any job, so it may not know one; nor may it know the test phone."""
    assert violations(src, "heads/livekit/phone", package="order_agent.heads.livekit.phone") != []


def test_controller_may_not_import_jobs():
    assert violations("from order_agent.jobs import x", "controller") != []
    assert violations("from order_agent.jobs.restaurant import x", "model") != []


@pytest.mark.parametrize("layer", ["model", "controller"])
def test_model_and_controller_ban_livekit(layer):
    assert violations("import livekit", layer) != []
    assert violations("from livekit.agents import Agent", layer) != []


def test_rules_accept_intended_imports():
    livekit_head = (
        "import livekit.agents\nfrom livekit.agents import Agent\nimport faster_whisper\nimport numpy\n"
        "from order_agent.jobs.restaurant import x\nfrom order_agent.heads.shared.stt import y\n"
        "from order_agent.controller import CallController\nfrom order_agent.config import Settings\n"
    )
    assert violations(livekit_head, "heads/livekit", package="order_agent.heads.livekit") == []
    voice_head = "import pipecat\nfrom order_agent.jobs.restaurant import x\nfrom order_agent.heads.shared.stt import y\n"
    assert violations(voice_head, "heads/voice", package="order_agent.heads.voice") == []
    job = "from order_agent.controller import CallController\nfrom order_agent.model.brief import OrderBrief\n"
    assert violations(job, "jobs", package="order_agent.jobs") == []
    shared = "from order_agent.jobs.restaurant import x\nfrom order_agent.heads.shared.stt import y\nimport numpy\n"
    assert violations(shared, "heads/shared", package="order_agent.heads.shared") == []


# --- spec 015: capabilities (FR-011, FR-012)


@pytest.mark.parametrize(
    "src",
    [
        "import livekit",
        "import pipecat",
        "from order_agent.heads.livekit.cart import RpcConnector",
        "from order_agent.jobs.talk_to_order.job import TalkToOrderJob",
        "from order_agent.jobs.help_line.guard import PriceGuard",
        "from order_agent.config import Settings",
        "import loguru",
    ],
)
def test_checker_catches_forbidden_capability_imports(src):
    assert violations(src, "jobs/capabilities", package="order_agent.jobs.capabilities") != []


def test_checker_accepts_clean_capability_snippet():
    src = (
        "from decimal import Decimal\nfrom pydantic import BaseModel\n"
        "from order_agent.model.vertical import Catalogue\nfrom order_agent.controller.toolspecs import ToolSpec\n"
        "from order_agent.controller.tools import ToolOutcome\nfrom order_agent.jobs.capabilities.base import Capability\n"
    )
    assert violations(src, "jobs/capabilities", package="order_agent.jobs.capabilities") == []


def test_capabilities_name_no_shop_and_no_industry():
    """FR-012: a capability's code holds no shop's or industry's names, items or wording; they come from the package."""
    import re

    from order_agent.model.vertical import list_verticals

    words = {"pizza", "restaurant", "rupee", "rupees", "pkr", "biryani", "clinic", "hotel", "doctor"}
    for vertical in list_verticals(ROOT.parent / "verticals"):
        words |= {vertical.id, vertical.kind, vertical.catalogue.name.lower(), vertical.catalogue.currency.lower()}
        for item in vertical.catalogue.items():
            words |= {item.id, item.name.lower(), *(w.lower() for w in item.also)}
    for path in sorted((ROOT / "jobs" / "capabilities").rglob("*.py")):
        text = path.read_text(encoding="utf-8").lower()
        found = sorted(w for w in words if re.search(rf"(?<![\w-]){re.escape(w)}(?![\w-])", text))
        assert found == [], f"{path.name} names {found}"
