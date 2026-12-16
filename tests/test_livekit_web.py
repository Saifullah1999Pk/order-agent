"""The LiveKit head's web routes on the existing web app: the page, the jobs API and the import rule for web.py
(spec 011, contracts/page-data.md, contracts/join-pass.md, FR-010)."""

import ast
import subprocess
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from order_agent.config import Settings
from order_agent.heads.livekit.web import LiveKitCalls, register_livekit
from order_agent.jobs.registry import RESTAURANT_FIELDS, JobRegistry
from order_agent.model.restaurant import GoalInput

ROOT = Path(__file__).resolve().parent.parent
RESTAURANTS = ROOT / "restaurants"
WEB = ROOT / "order_agent" / "heads" / "livekit" / "web.py"


def _noon() -> datetime:
    return datetime(2026, 12, 9, 12, 0)


def _client() -> TestClient:
    app = FastAPI()
    no_phones = Settings(phones_path=Path("no-such-phones.yaml"))  # this folder may hold the tester's real phones.yaml
    calls = LiveKitCalls(lambda: no_phones, JobRegistry(RESTAURANTS), clock=_noon)
    register_livekit(app, calls=calls)
    return TestClient(app, follow_redirects=False)


def test_jobs_api_matches_page_data_contract():
    response = _client().get("/api/livekit/jobs")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    jobs = response.json()
    assert jobs == JobRegistry(RESTAURANTS).page_data(_noon())
    assert [j["job_id"] for j in jobs] == ["restaurant_order", "help_line"]  # Stage 2 (T082) adds the help line
    for job in jobs:
        assert set(job) == {"job_id", "title", "help", "choices", "fields", "defaults"}
        assert job["choices"]
        for choice in job["choices"]:
            assert set(choice) == {"id", "name", "subtitle", "label", "sections", "facts"}
            for section in choice["sections"]:
                for item in section["items"]:
                    assert isinstance(item["price_pkr"], str)
                    Decimal(item["price_pkr"])  # an amount as a string, never a float
            for fact in choice["facts"]:
                assert set(fact) == {"label", "value"} and isinstance(fact["value"], str)
            assert choice["id"] in job["defaults"]
        for field in job["fields"]:
            assert field["type"] in {"text", "number", "list", "time"}
        for defaults in job["defaults"].values():
            assert set(defaults) == {f["name"] for f in job["fields"]}
            if job["job_id"] == "restaurant_order":  # Stage 2 (T082): the help line has no fields
                assert isinstance(defaults["budget_pkr"], str)


def test_jobs_api_field_limits_equal_the_server_validators():
    fields = {f["name"]: f for f in RESTAURANT_FIELDS}
    schema = GoalInput.model_json_schema()["properties"]
    assert fields["what"]["max"] == schema["what"]["maxLength"]
    assert fields["avoid"]["max_items"] == schema["avoid"]["maxItems"]


def test_jobs_api_broken_restaurant_file_is_a_plain_500(tmp_path):
    (tmp_path / "broken.yaml").write_text("id: [unclosed", encoding="utf-8")
    app = FastAPI()
    register_livekit(app, calls=LiveKitCalls(lambda: Settings(), JobRegistry(tmp_path), clock=_noon))
    response = TestClient(app).get("/api/livekit/jobs")
    assert response.status_code == 500
    assert response.json() == {"error": "jobs_unavailable", "message": "The jobs could not be loaded"}


def test_livekit_page_served_with_no_cache():
    client = _client()
    for path in ("/livekit", "/livekit/"):
        page = client.get(path)
        assert page.status_code == 200, path
        assert page.headers["content-type"].startswith("text/html")
        assert page.headers["cache-control"] == "no-cache"
        assert page.headers["x-content-type-options"] == "nosniff"
    for name, kind in (("app.js", "text/javascript"), ("style.css", "text/css")):
        response = client.get("/livekit/" + name)
        assert response.status_code == 200 and response.headers["content-type"].startswith(kind)
        assert response.headers["cache-control"] == "no-cache"
    vendor = client.get("/livekit/vendor/livekit-client.esm.mjs")
    assert vendor.status_code == 200 and vendor.headers["content-type"].startswith("text/javascript")
    assert "immutable" in vendor.headers["cache-control"]
    assert client.get("/livekit/vendor/LICENSES.txt").status_code == 200
    assert client.head("/livekit").content == b""


def test_livekit_page_files_only():
    client = _client()
    for path in ("/livekit/web.py", "/livekit/..%2Fweb.py", "/livekit/vendor/", "/livekit/index.htm",
                 "/livekit/%2E%2E/callbacks.py"):
        assert client.get(path).status_code == 404, path


def test_web_module_imports_only_livekit_api():
    tree = ast.parse(WEB.read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module or "")
            names.update(f"{node.module}.{a.name}" for a in node.names)
    livekit = {n for n in names if n == "livekit" or n.startswith("livekit.")}
    assert livekit == {"livekit", "livekit.api"}  # `from livekit import api`
    assert not {n for n in names if n.split(".")[0] in {"fastapi", "starlette", "uvicorn", "pipecat"}}
    # Nothing that loads the agent; the phone package's data modules are light (spec 012), as the check below proves.
    light = tuple(f"order_agent.heads.livekit.phone.{m}" for m in ("phones", "records", "results", "rooms"))
    assert [n for n in names if n.startswith("order_agent.heads.livekit") and not n.startswith(light)] == []
    loaded = subprocess.run(
        [sys.executable, "-c", "import sys, order_agent.heads.livekit.web; "
         "print(sorted(m for m in sys.modules if m.startswith(('livekit.agents', 'livekit.rtc', 'livekit.plugins'))))"],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert loaded == "[]"
