"""T028: root bot.py is an entry shim over order_agent.heads.voice.pipeline."""

import ast
import inspect
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_bot_exposes_the_pipecat_entry_points():
    import bot
    from order_agent.heads.voice import pipeline

    assert inspect.iscoroutinefunction(bot.bot)
    assert bot.run_bot is pipeline.run_bot
    assert set(bot.transport_params) == {"webrtc", "eval"}
    assert not hasattr(bot, "OPENING_WAIT_SECS")  # the controller owns the opening wait


def test_pipeline_does_not_touch_nudge_or_call_state_internals():
    import order_agent.heads.voice.pipeline as pipeline

    tree = ast.parse(Path(pipeline.__file__).read_text(encoding="utf-8"))
    banned = {"NudgeTracker", "NudgeScheduler", "CallState", "add_message"}
    seen = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            seen.add(node.id)
        elif isinstance(node, ast.Attribute):
            seen.add(node.attr)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            seen.update(a.name.split(".")[-1] for a in node.names)
    assert seen & banned == set()


def test_load_call_inputs_reads_the_environment(monkeypatch, tmp_path):
    from order_agent.heads.voice.pipeline import load_call_inputs

    brief_file = tmp_path / "brief.yaml"
    shutil.copy(ROOT / "briefs" / "example.yaml", brief_file)
    monkeypatch.setattr("order_agent.config.load_dotenv", lambda *a, **k: None)  # ignore the real .env
    monkeypatch.setenv("ORDER_BRIEF", str(brief_file))
    monkeypatch.setenv("ORDER_CALL_TIME", "2026-12-01T12:15:00")
    monkeypatch.setenv("ORDER_REPORTS_DIR", str(tmp_path / "reports"))
    monkeypatch.setenv("ORDER_AGENT_LLM_PROVIDER", "groq")
    settings, brief = load_call_inputs()
    assert settings.llm_provider == "groq"
    assert settings.reports_dir == tmp_path / "reports"
    assert brief.customer_name == "Ali Raza"
    assert brief.call_time.isoformat() == "2026-12-01T12:15:00"


def test_load_call_inputs_keeps_the_brief_call_time_when_no_override(monkeypatch, tmp_path):
    from order_agent.heads.voice.pipeline import load_call_inputs

    monkeypatch.setattr("order_agent.config.load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("ORDER_BRIEF", str(ROOT / "briefs" / "example.yaml"))
    monkeypatch.delenv("ORDER_CALL_TIME", raising=False)
    _, brief = load_call_inputs()
    assert brief.call_time.isoformat() == "2026-11-23T19:30:00"


def _served_app():
    from fastapi import FastAPI
    from fastapi.responses import RedirectResponse

    import bot

    app = FastAPI()

    def runner_main():  # what the runner's main() adds after our parts: /client and a / redirect
        @app.get("/client/")
        async def dev_client():
            return {"dev": "client"}

        @app.get("/", include_in_schema=False)
        async def root_redirect():
            return RedirectResponse(url="/client/")

    bot.serve(app=app, main=runner_main)
    return app


def _paths(app) -> dict:
    out = {}
    for route in app.router.routes:
        out.setdefault(route.path, set()).update(getattr(route, "methods", None) or set())
    return out


def test_livekit_routes_registered():
    paths = _paths(_served_app())
    assert {"GET"} <= paths["/livekit"]
    assert {"GET"} <= paths["/livekit/{name:path}"]
    assert {"GET"} <= paths["/api/livekit/jobs"]
    assert {"POST"} <= paths["/api/livekit/join"]
    assert {"POST"} <= paths["/internal/livekit/call-start"]
    assert {"POST"} <= paths["/internal/livekit/call-end"]


def test_livekit_routes_registered_once():
    from order_agent.heads.livekit.web import register_livekit

    app = _served_app()
    before = len(app.router.routes)
    register_livekit(app)
    assert len(app.router.routes) == before


def test_pipecat_routes_unchanged():
    from fastapi.testclient import TestClient

    from order_agent.heads.shared.call_slot import BusyStartMiddleware
    from order_agent.heads.voice.page_routes import PageFile, RestaurantsApi

    app = _served_app()
    by_path = {}
    for route in app.router.routes:  # the first route for a path wins (registration order)
        by_path.setdefault(route.path, route)
    assert isinstance(by_path["/"].endpoint, PageFile)
    assert isinstance(by_path["/page/{name:path}"].endpoint, PageFile)
    assert isinstance(by_path["/api/restaurants"].endpoint, RestaurantsApi)
    assert any(getattr(m, "cls", None) is BusyStartMiddleware for m in app.user_middleware)
    client = TestClient(app, follow_redirects=False)
    root = client.get("/")
    assert root.status_code == 200 and "/page/app.js" in root.text  # the Pipecat page, not the LiveKit one
    assert client.get("/client/").json() == {"dev": "client"}
    assert client.get("/api/restaurants").status_code == 200
