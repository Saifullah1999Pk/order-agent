"""The LiveKit agent server: job requests, the entrypoint and the call's end (spec 011, research R1/R9,
contracts/agent-callbacks.md, FR-013). Fakes only: no LiveKit server, no model loading, no network."""

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from order_agent.config import Settings
from order_agent.heads.livekit import server
from order_agent.heads.livekit.server import CallServer, read_dispatch
from order_agent.jobs.registry import JobRegistry
from order_agent.jobs.restaurant_order.job import RestaurantOrderJob

ROOT = Path(__file__).resolve().parent.parent
RESTAURANTS = ROOT / "restaurants"
NOW = datetime(2026, 12, 9, 12, 0)


def _metadata(**overrides) -> str:
    registry = JobRegistry(RESTAURANTS)
    page = registry.page_data(NOW)[0]
    choice = page["choices"][0]["id"]
    data = {"call_id": "c-1", "job_id": page["job_id"], "choice_id": choice, "fields": page["defaults"][choice]}
    data.update(overrides)
    return json.dumps(data)


class FakeCallbacks:
    def __init__(self, start_ok: bool = True, start_status: int | None = None) -> None:
        self.start_status = start_status if start_status is not None else (200 if start_ok else 409)
        self.log: list[tuple] = []

    async def call_start_status(self, call_id, room, job_id):
        self.log.append(("call_start", call_id, room, job_id))
        return None if self.start_status == 0 else self.start_status  # 0: no answer (timed out, unreachable)

    async def call_end(self, call_id, room, outcome, report):
        self.log.append(("call_end", call_id, room, outcome, report))
        return True


class FakeRequest:
    def __init__(self, metadata: str, room: str = "call-c-1", log: list | None = None) -> None:
        self.job = SimpleNamespace(metadata=metadata, id="AJ_1")
        self.room = SimpleNamespace(name=room)
        self.log = log if log is not None else []

    accept_error: Exception | None = None

    async def accept(self, **kwargs):
        self.log.append(("accept", kwargs))
        if self.accept_error is not None:
            raise self.accept_error

    async def reject(self, **kwargs):
        self.log.append(("reject", kwargs))


class FakeCtx:
    def __init__(self, metadata: str, room: str = "call-c-1") -> None:
        self.job = SimpleNamespace(metadata=metadata, id="AJ_1")
        self.room = SimpleNamespace(name=room)
        self.proc = SimpleNamespace(userdata={})
        self.shutdown_callbacks = []
        self.shutdowns = []

    def add_shutdown_callback(self, callback):
        self.shutdown_callbacks.append(callback)

    def shutdown(self, reason: str = ""):
        self.shutdowns.append(reason)

    async def run_shutdown(self):
        for callback in self.shutdown_callbacks:
            await callback()


class Rig:
    def __init__(self, tmp_path, start_ok: bool = True, start_status: int | None = None) -> None:
        self.callbacks = FakeCallbacks(start_ok, start_status)
        self.started: list = []

        async def start_session(ctx, call, settings):
            self.started.append((ctx, call, settings))

        self.settings = Settings(reports_dir=tmp_path / "reports")
        self.server = CallServer(self.settings, registry=JobRegistry(RESTAURANTS), callbacks=self.callbacks,
                                 start_session=start_session, clock=lambda: NOW)


async def test_on_request_posts_call_start_then_accepts(tmp_path):
    rig = Rig(tmp_path)
    log = rig.callbacks.log
    request = FakeRequest(_metadata(), log=log)
    await rig.server.on_request(request)
    assert [entry[0] for entry in log] == ["call_start", "accept"]
    assert log[0] == ("call_start", "c-1", "call-c-1", "restaurant_order")


async def test_on_request_rejects_when_not_current(tmp_path):
    rig = Rig(tmp_path, start_ok=False)
    request = FakeRequest(_metadata(), log=rig.callbacks.log)
    await rig.server.on_request(request)
    assert [entry[0] for entry in rig.callbacks.log] == ["call_start", "reject"]


@pytest.mark.parametrize("metadata", ["", "not json", "[]", json.dumps({"job_id": "restaurant_order"}),
                                      _metadata(call_id=""), _metadata(job_id="nope"),
                                      _metadata(choice_id="no_such_restaurant")])
async def test_on_request_rejects_bad_metadata_without_call_start(tmp_path, metadata):
    rig = Rig(tmp_path)
    request = FakeRequest(metadata, log=rig.callbacks.log)
    await rig.server.on_request(request)
    assert [entry[0] for entry in rig.callbacks.log] == ["reject"]


async def test_accept_failure_after_call_start_posts_call_end(tmp_path):
    """Review I1 (a): the app made the call active; the job never runs, so the slot must be freed now."""
    rig = Rig(tmp_path)
    request = FakeRequest(_metadata(), log=rig.callbacks.log)
    request.accept_error = RuntimeError("worker gone")
    await rig.server.on_request(request)
    assert [entry[0] for entry in rig.callbacks.log] == ["call_start", "accept", "call_end"]
    assert rig.callbacks.log[-1] == ("call_end", "c-1", "call-c-1", "no_report", "")


@pytest.mark.parametrize("status", [0, 500, 403])
async def test_call_start_without_a_clear_answer_rejects_and_posts_call_end(tmp_path, status):
    """Review I1 (b): a call-start that timed out (0: no answer) or failed may still have made the call active in
    the app; the agent rejects the job and frees the slot. Only a clear 409 (another call) posts nothing."""
    rig = Rig(tmp_path, start_status=status)
    await rig.server.on_request(FakeRequest(_metadata(), log=rig.callbacks.log))
    assert [entry[0] for entry in rig.callbacks.log] == ["call_start", "reject", "call_end"]
    assert rig.callbacks.log[-1] == ("call_end", "c-1", "call-c-1", "no_report", "")


async def test_job_that_cannot_be_built_still_posts_call_end(tmp_path, monkeypatch):
    """Review I1 (c): the call-end callback is registered before the job is built, so any failure frees the slot."""
    rig = Rig(tmp_path)

    def broken(*_args):
        raise RuntimeError("menu file unreadable")

    monkeypatch.setattr(rig.server.registry, "create", broken)
    ctx = FakeCtx(_metadata())
    await rig.server.entrypoint(ctx)
    assert rig.started == [] and ctx.shutdowns
    await ctx.run_shutdown()
    assert rig.callbacks.log[-1] == ("call_end", "c-1", "call-c-1", "no_report", "")


def test_read_dispatch_does_not_refuse_a_deliver_by_checked_moments_ago():
    # the web app checked the time when it issued the pass; a second later the agent must not refuse the same call
    call_id, request = read_dispatch(_metadata(), JobRegistry(RESTAURANTS))
    assert call_id == "c-1" and request.job_id == "restaurant_order"


async def test_entrypoint_reads_job_and_request_from_dispatch_metadata(tmp_path):
    rig = Rig(tmp_path)
    metadata = _metadata()
    ctx = FakeCtx(metadata)
    await rig.server.entrypoint(ctx)
    assert len(rig.started) == 1
    started_ctx, call, settings = rig.started[0]
    assert started_ctx is ctx and settings is rig.settings
    assert isinstance(call.job, RestaurantOrderJob)
    restaurant_name = next(c["name"] for c in JobRegistry(RESTAURANTS).page_data(NOW)[0]["choices"]
                           if c["id"] == json.loads(metadata)["choice_id"])
    assert restaurant_name in call.instructions  # the brief is for the restaurant the dispatch named
    assert call.reports_dir == tmp_path / "reports"
    assert len(ctx.shutdown_callbacks) == 1


async def test_entrypoint_with_bad_metadata_ends_the_job(tmp_path):
    rig = Rig(tmp_path)
    ctx = FakeCtx(_metadata(job_id="nope"))
    await rig.server.entrypoint(ctx)
    assert rig.started == [] and ctx.shutdowns


async def test_shutdown_callback_posts_call_end_with_report_file_name(tmp_path):
    rig = Rig(tmp_path)
    ctx = FakeCtx(_metadata())
    await rig.server.entrypoint(ctx)
    call = rig.started[0][1]
    path = await call.finish("not_ordered", "test ending")
    await ctx.run_shutdown()
    assert rig.callbacks.log[-1] == ("call_end", "c-1", "call-c-1", "not_ordered", path.name)
    assert "/" not in path.name and "\\" not in path.name  # the file name only


async def test_caller_disconnect_writes_call_dropped(tmp_path):
    rig = Rig(tmp_path)
    ctx = FakeCtx(_metadata())
    await rig.server.entrypoint(ctx)
    call = rig.started[0][1]
    await ctx.run_shutdown()  # the caller left: the session closed and the job shut down, no end_call
    assert call.report is not None and call.report.outcome == "call_dropped"
    assert call.report_path.is_file()
    end = rig.callbacks.log[-1]
    assert end[:4] == ("call_end", "c-1", "call-c-1", "call_dropped") and end[4] == call.report_path.name


async def test_call_end_is_posted_even_if_the_report_cannot_be_written(tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    ctx = FakeCtx(_metadata())
    await rig.server.entrypoint(ctx)
    call = rig.started[0][1]

    async def broken_drop():
        raise OSError("disk full")

    monkeypatch.setattr(call, "drop", broken_drop)
    await ctx.run_shutdown()
    assert rig.callbacks.log[-1] == ("call_end", "c-1", "call-c-1", "no_report", "")


async def test_session_start_failure_still_ends_the_call(tmp_path):
    rig = Rig(tmp_path)

    async def failing(ctx, call, settings):
        raise RuntimeError("no model")

    rig.server._start_session = failing
    ctx = FakeCtx(_metadata())
    await rig.server.entrypoint(ctx)
    assert ctx.shutdowns  # the job ends; its shutdown callback then posts call-end
    await ctx.run_shutdown()
    assert rig.callbacks.log[-1][0] == "call_end"


def test_server_options(monkeypatch):
    built = server.build_server(Settings(livekit_url="ws://localhost:7880", livekit_api_key="devkey",
                                         livekit_api_secret="unit-test-signing-key"))
    assert built._agent_name == "order-agent"  # explicit dispatch only (research R1)
    assert built._num_idle_processes == 1
    assert built.setup_fnc is server.prewarm
    assert built._entrypoint_fnc is server.entrypoint
    assert built._request_fnc is server.on_request

    loads = []
    monkeypatch.setattr(server, "load_settings", lambda: Settings(whisper_model="tiny"))
    monkeypatch.setattr(server, "load_speech_models", lambda s: loads.append(("speech", s.whisper_model)) or "models")
    monkeypatch.setattr(server, "preload_turn_detector", lambda: loads.append(("turn",)))
    proc = SimpleNamespace(userdata={})
    server.prewarm(proc)
    assert loads == [("speech", "tiny"), ("turn",)]  # Whisper, Kokoro and VAD in one load, then the turn detector
    assert proc.userdata[server.MODELS_KEY] == "models"


def test_the_agent_registers_under_the_name_in_the_settings():
    """Spec 012 FR-014: a test agent has its own dispatch name, so test calls never reach the live one."""
    built = server.build_server(Settings(livekit_url="ws://localhost:7880", livekit_api_key="devkey",
                                         livekit_api_secret="unit-test-signing-key", livekit_name="order-agent-test"))
    assert built._agent_name == "order-agent-test"


def test_prewarm_skips_the_turn_detector_with_vad_turns(monkeypatch):
    loads = []
    monkeypatch.setattr(server, "load_settings", lambda: Settings(turn="vad"))
    monkeypatch.setattr(server, "load_speech_models", lambda s: loads.append("speech") or "models")
    monkeypatch.setattr(server, "preload_turn_detector", lambda: loads.append("turn"))
    server.prewarm(SimpleNamespace(userdata={}))
    assert loads == ["speech"]


def test_main_module_runs_the_cli(monkeypatch):
    import importlib

    ran = []
    monkeypatch.setattr(server, "run", lambda: ran.append(True))
    main = importlib.import_module("order_agent.heads.livekit.__main__")
    main.main()
    assert ran == [True]


async def test_a_talk_to_order_call_gets_the_pages_cart(tmp_path):
    """Spec 015 T009: the job is built with a connector that asks this call's caller (its page) by RPC."""
    from order_agent.heads.livekit.cart import RpcCart
    from order_agent.jobs.talk_to_order.job import TalkToOrderJob

    rig = Rig(tmp_path)
    ctx = FakeCtx(json.dumps({"call_id": "c-1", "job_id": "talk_to_order", "choice_id": "demo_pizza", "fields": {}}))
    await rig.server.entrypoint(ctx)
    (_, call, _) = rig.started[0]
    assert isinstance(call.job, TalkToOrderJob)
    connector = call.job.ordering.connector
    assert isinstance(connector, RpcCart) and connector.caller == "caller-c-1" and connector._room is ctx.room


def test_a_broken_shop_package_stops_the_agent_from_starting(tmp_path):
    """Spec 015 FR-009, FR-013, FR-016: checked when the agent starts, not only when a call comes."""
    import shutil

    folder = tmp_path / "verticals" / "pizza"
    shutil.copytree(ROOT / "verticals" / "pizza", folder)
    text = (folder / "vertical.yaml").read_text(encoding="utf-8").replace("[catalog, ordering]", "[catalog, ordering, magic]")
    (folder / "vertical.yaml").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="magic"):
        CallServer(Settings(reports_dir=tmp_path), registry=JobRegistry(RESTAURANTS, tmp_path / "verticals"),
                   callbacks=FakeCallbacks())
