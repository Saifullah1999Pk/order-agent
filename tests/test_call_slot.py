"""Task 7: one call at a time (the slot and the busy /start answer), and the call result sent to the page."""

from datetime import datetime
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pipecat.frames.frames import EndWorkerFrame

from order_agent.heads.voice.call_slot import BUSY_TEXT, CALL_SLOT, CallSlot, register_call_slot, run_in_slot
from order_agent.heads.voice.hooks import CallResultSender, PipecatHooks, call_result_message
from order_agent.model.report import CallReport


def test_busy_text_is_verbatim():
    assert BUSY_TEXT == "Someone is on a call right now, try again in a minute"


def test_slot_single_holder():
    slot = CallSlot()
    assert not slot.busy
    assert slot.try_acquire()
    assert slot.busy
    assert not slot.try_acquire()
    slot.release()
    assert not slot.busy
    assert slot.try_acquire()


def test_module_slot_starts_free():
    assert isinstance(CALL_SLOT, CallSlot)
    assert not CALL_SLOT.busy


async def test_slot_held_while_the_call_runs_and_released_after():
    slot, seen = CallSlot(), []

    async def call():
        seen.append(slot.busy)

    assert await run_in_slot(slot, call) is True
    assert seen == [True]
    assert not slot.busy


async def test_slot_released_after_exception():
    slot = CallSlot()

    async def call():
        raise RuntimeError("pipeline crashed")

    with pytest.raises(RuntimeError):
        await run_in_slot(slot, call)
    assert not slot.busy


async def test_busy_slot_does_not_run_the_call_and_stays_held():
    slot, ran = CallSlot(), []
    slot.try_acquire()

    async def call():
        ran.append(True)

    assert await run_in_slot(slot, call) is False
    assert ran == []
    assert slot.busy  # the first call still holds it


def _app(slot: CallSlot) -> FastAPI:
    app = FastAPI()

    @app.post("/start")
    async def start():
        return {"sessionId": "abc"}

    @app.get("/client/")
    async def client():
        return {"ok": True}

    register_call_slot(app, slot=slot)
    return app


def test_start_refused_while_busy():
    slot = CallSlot()
    client = TestClient(_app(slot))
    assert client.post("/start", json={"body": {}}).json() == {"sessionId": "abc"}

    slot.try_acquire()
    refused = client.post("/start", json={"body": {"restaurant_id": "bundu_khan"}})
    assert refused.status_code == 409
    assert refused.json() == {"error": "busy", "message": "Someone is on a call right now, try again in a minute"}
    assert client.get("/client/").json() == {"ok": True}  # only /start is refused

    slot.release()
    passed = client.post("/start", json={})
    assert passed.status_code == 200 and passed.json() == {"sessionId": "abc"}


def test_register_call_slot_twice_adds_one_middleware():
    app = FastAPI()
    register_call_slot(app, slot=CallSlot())
    register_call_slot(app, slot=CallSlot())
    assert len(app.user_middleware) == 1


def test_bot_registers_the_slot_before_starting_the_runner():
    import bot
    from order_agent.heads.voice.call_slot import BusyStartMiddleware

    app, started = FastAPI(), []

    def main():
        started.append([m.cls for m in app.user_middleware])

    bot.serve(app=app, main=main)
    assert started == [[BusyStartMiddleware]]  # registered before main() runs the server


def _report(**over) -> CallReport:
    data = dict(
        outcome="ordered",
        reason="order placed",
        items=[
            {"name": "chicken tikka", "line_item": "chicken tikka", "quantity": 2, "unit_price_pkr": Decimal("650")},
            {"name": "naan", "line_item": "naan", "quantity": 4, "unit_price_pkr": "60"},
            {"name": "raita", "line_item": "raita", "quantity": 1, "unit_price_pkr": None},
        ],
        delivery_fee_pkr=Decimal("150"),
        tax_pkr=Decimal("0"),
        cart_total_pkr=None,
        quoted_total_pkr=Decimal("1840.50"),
        delivery_eta=datetime(2026, 12, 9, 21, 5),
        tool_events=[],
        transcript=[],
        started_at=datetime(2026, 12, 9, 20, 0),
        ended_at=datetime(2026, 12, 9, 20, 4),
    )
    data.update(over)
    return CallReport(**data)


def test_call_result_message_from_report():
    assert call_result_message(_report()) == {
        "type": "call_result",
        "outcome": "ordered",
        "reason": "order placed",
        "items": [
            {"name": "chicken tikka", "quantity": 2, "unit_price_pkr": "650"},
            {"name": "naan", "quantity": 4, "unit_price_pkr": "60"},
            {"name": "raita", "quantity": 1, "unit_price_pkr": None},
        ],
        "total_pkr": "1840.50",
        "delivery_eta": "21:05",
    }


def test_call_result_total_falls_back_to_the_cart_and_may_be_unknown():
    msg = call_result_message(_report(quoted_total_pkr=None, cart_total_pkr=Decimal("1690")))
    assert msg["total_pkr"] == "1690"
    msg = call_result_message(_report(outcome="not_ordered", items=[], quoted_total_pkr=None, delivery_eta=None))
    assert msg["total_pkr"] is None and msg["delivery_eta"] is None and msg["items"] == []


class _Sent:
    def __init__(self, fail: bool = False):
        self.messages, self.fail = [], fail

    async def __call__(self, data):
        if self.fail:
            raise RuntimeError("transport gone")
        self.messages.append(data)


async def test_sender_sends_once_while_connected():
    sent, report = _Sent(), _report()
    sender = CallResultSender(sent, lambda: report)
    assert await sender.send() is False  # not connected yet
    sender.connected = True
    assert await sender.send() is True
    assert await sender.send() is False  # once only
    assert sent.messages == [call_result_message(report)]


async def test_sender_skips_without_report_or_after_disconnect():
    sent, holder = _Sent(), {"report": None}
    sender = CallResultSender(sent, lambda: holder["report"])
    sender.connected = True
    assert await sender.send() is False
    sender.connected = False
    holder["report"] = _report()
    assert await sender.send() is False
    assert sent.messages == []


async def test_sender_never_raises():
    sender = CallResultSender(_Sent(fail=True), lambda: _report())
    sender.connected = True
    assert await sender.send() is False


class _Transport:
    def __init__(self):
        self.handlers = {}

    def event_handler(self, name):
        def register(fn):
            self.handlers[name] = fn
            return fn

        return register


async def test_sender_follows_the_transport_connection():
    transport, sender = _Transport(), CallResultSender(_Sent(), lambda: _report())
    sender.watch(transport)
    await transport.handlers["on_client_connected"](transport, object())
    assert sender.connected
    await transport.handlers["on_client_disconnected"](transport, object())
    assert not sender.connected


class _LLM:
    def __init__(self, log):
        self.log = log

    async def push_frame(self, frame, *args, **kwargs):
        self.log.append(frame)


async def test_hangup_sends_the_result_before_ending():
    log = []

    async def before():
        log.append("call_result")

    await PipecatHooks(None, None, _LLM(log), before_hangup=before).hangup()
    assert log[0] == "call_result" and isinstance(log[1], EndWorkerFrame)


async def test_hangup_still_ends_when_the_result_fails():
    log = []

    async def before():
        raise RuntimeError("boom")

    await PipecatHooks(None, None, _LLM(log), before_hangup=before).hangup()
    assert len(log) == 1 and isinstance(log[0], EndWorkerFrame)


def test_importing_bot_does_not_load_the_runner():
    """pipecat.runner.run calls load_dotenv(override=True) at import: a plain `import bot` must not."""
    import subprocess
    import sys
    from pathlib import Path

    code = "import sys, bot; print('pipecat.runner.run' in sys.modules)"
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=Path(__file__).resolve().parent.parent,
        capture_output=True, text=True, check=True,
    ).stdout
    assert out.strip().splitlines()[-1] == "False"


def test_run_bot_holds_the_slot_and_builds_each_call_from_the_request():
    import inspect

    from order_agent.heads.voice import pipeline

    assert "run_in_slot(CALL_SLOT, " in inspect.getsource(pipeline.run_bot)
    src = inspect.getsource(pipeline.run_call)
    assert "brief_for_call(runner_args.body, settings, karachi_now())" in src
    assert "build_stt(settings, brief, menu_names)" in src
    assert "before_hangup=result.send" in src
    assert src.count("await result.send()") == 2  # after an idle timeout, and after any other ending


# --- /start validates the page's call request before any bot starts (same rules as brief_for_call)

def _noon():
    from datetime import datetime

    return datetime(2026, 12, 9, 12, 0)  # a fixed Karachi clock: the 22:00 goals are always far enough away


def _echo_app(slot: CallSlot | None = None, clock=_noon) -> FastAPI:
    from pathlib import Path

    from fastapi import Request

    app = FastAPI()

    @app.post("/start")
    async def start(request: Request):
        return {"received": await request.json()}  # proves the middleware hands the body on intact

    register_call_slot(app, slot=slot or CallSlot(), restaurants_dir=Path(__file__).resolve().parent.parent / "restaurants",
                       clock=clock)
    return app


_GOOD_GOAL = {"what": "Dinner for 2", "budget_pkr": 2000, "avoid": ["beef"], "deliver_by": "22:00"}


def test_start_with_a_valid_request_passes_through_with_its_body():
    request = {"transport": "webrtc", "body": {"restaurant_id": "bundu_khan", "goal": _GOOD_GOAL}}
    response = TestClient(_echo_app()).post("/start", json=request)
    assert response.status_code == 200
    assert response.json() == {"received": request}


@pytest.mark.parametrize(
    "request_json",
    [{}, {"body": {}}, {"transport": "webrtc"}, {"body": None}],
)
def test_start_without_a_call_request_passes_through(request_json):
    """The developer client at /client/ sends no body: it keeps today's brief file."""
    response = TestClient(_echo_app()).post("/start", json=request_json)
    assert response.status_code == 200 and response.json() == {"received": request_json}


def test_start_with_no_json_passes_through():
    response = TestClient(_echo_app(), raise_server_exceptions=False).post("/start", content=b"")
    assert response.status_code != 400


@pytest.mark.parametrize(
    "body, message",
    [
        ({"restaurant_id": "kfc", "goal": _GOOD_GOAL}, "unknown restaurant: 'kfc'"),
        ({"restaurant_id": "bundu_khan", "goal": {**_GOOD_GOAL, "budget_pkr": -5}}, "invalid goal: budget_pkr"),
        ({"goal": _GOOD_GOAL}, "the call request has no restaurant_id"),
        ({"restaurant_id": "bundu_khan", "goal": "cheap"}, "the goal must be an object"),
    ],
)
def test_start_with_a_bad_call_request_is_refused(body, message):
    response = TestClient(_echo_app()).post("/start", json={"body": body})
    assert response.status_code == 400
    data = response.json()
    assert data["error"] == "bad_request" and data["message"].startswith(message)


def test_bad_request_message_is_the_brief_for_call_text():
    from datetime import datetime
    from pathlib import Path

    from order_agent.config import Settings
    from order_agent.heads.voice.call_request import brief_for_call

    body = {"restaurant_id": "bundu_khan", "goal": {**_GOOD_GOAL, "budget_pkr": -5}}
    root = Path(__file__).resolve().parent.parent
    with pytest.raises(ValueError) as bot_side:
        brief_for_call(body, Settings(), datetime(2026, 12, 9, 20, 0), restaurants_dir=root / "restaurants")
    response = TestClient(_echo_app()).post("/start", json={"body": body})
    assert response.json()["message"] == str(bot_side.value)


def test_start_refuses_a_deliver_by_too_soon():
    """Final review #3: at 21:30 Karachi time, 22:00 at Bundu Khan (45 minutes) cannot be met."""
    from datetime import datetime

    app = _echo_app(clock=lambda: datetime(2026, 12, 9, 21, 30))
    response = TestClient(app).post("/start", json={"body": {"restaurant_id": "bundu_khan", "goal": _GOOD_GOAL}})
    assert response.status_code == 400
    assert response.json() == {
        "error": "bad_request",
        "message": "That delivery time is too soon: Bundu Khan needs about 45 minutes. Choose 22:15 or later.",
    }
    late = {**_GOOD_GOAL, "deliver_by": "00:30"}
    app = _echo_app(clock=lambda: datetime(2026, 12, 9, 23, 0))
    assert TestClient(app).post("/start", json={"body": {"restaurant_id": "bundu_khan", "goal": late}}).status_code == 200


def test_start_checks_against_karachi_time_by_default():
    from order_agent.heads.voice.call_request import karachi_now
    from order_agent.heads.voice.call_slot import BusyStartMiddleware

    assert BusyStartMiddleware(None).clock is karachi_now


def test_busy_answer_comes_before_validation():
    slot = CallSlot()
    slot.try_acquire()
    response = TestClient(_echo_app(slot)).post("/start", json={"body": {"restaurant_id": "kfc"}})
    assert response.status_code == 409


def test_bot_main_path_calls_serve_then_the_runner_with_its_arguments():
    """How the server's systemd unit runs it: `python bot.py -t webrtc ...` registers the slot, then runs main()."""
    import subprocess
    import sys
    from pathlib import Path

    code = (
        "import runpy, sys\n"
        "import pipecat.runner.run as run\n"
        "from order_agent.heads.voice.call_slot import BusyStartMiddleware\n"
        "def fake_main():\n"
        "    print('MAIN', sys.argv[1:], [m.cls is BusyStartMiddleware for m in run.app.user_middleware])\n"
        "run.main = fake_main\n"
        "sys.argv = ['bot.py', '-t', 'webrtc', '--host', '0.0.0.0']\n"
        "runpy.run_path('bot.py', run_name='__main__')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=Path(__file__).resolve().parent.parent,
        capture_output=True, text=True, check=True,
    ).stdout
    assert "MAIN ['-t', 'webrtc', '--host', '0.0.0.0'] [True]" in out


# --- final review #5: a page that leaves while the bot is still building frees the slot at once

class _FakeTransport:
    """Just enough of a Pipecat transport: named events with handlers, fired by the test."""

    def __init__(self) -> None:
        self.handlers: dict[str, list] = {}

    def event_handler(self, name):
        def register(handler):
            self.handlers.setdefault(name, []).append(handler)
            return handler
        return register

    async def fire(self, name, *args):
        for handler in self.handlers.get(name, []):
            await handler(self, *args)


class _FakeConnection:
    def __init__(self) -> None:
        self.closed = False

    async def disconnect(self):
        self.closed = True


def test_disconnect_watch_sets_its_flag():
    import asyncio

    from order_agent.heads.voice.pipeline import DisconnectWatch

    transport = _FakeTransport()
    left = DisconnectWatch(transport)
    assert not left.gone
    asyncio.run(transport.fire("on_client_disconnected", object()))
    assert left.gone


def test_run_call_skips_the_build_when_the_page_already_left(monkeypatch, brief):
    import asyncio
    from types import SimpleNamespace

    from order_agent.config import Settings
    from order_agent.heads.voice import pipeline

    monkeypatch.setattr(pipeline, "load_settings", lambda: Settings(google_api_key="g", llm_provider="groq"))
    monkeypatch.setattr(pipeline, "brief_for_call", lambda body, settings, now: (brief, None))

    def no_build(*args, **kwargs):
        raise AssertionError("the call was built for a page that had left")

    monkeypatch.setattr(pipeline, "build_stt", no_build)
    monkeypatch.setattr(pipeline, "CallController", no_build)
    transport = _FakeTransport()
    left = pipeline.DisconnectWatch(transport)
    asyncio.run(transport.fire("on_client_disconnected", object()))
    asyncio.run(pipeline.run_call(transport, SimpleNamespace(body=None), left))


def test_run_call_checks_the_flag_right_before_running():
    import inspect

    from order_agent.heads.voice import pipeline

    src = inspect.getsource(pipeline.run_call)
    before_run = src[: src.index("await runner.run()")].rstrip().splitlines()
    assert "left.gone" in "\n".join(before_run[-3:])
    bot_src = inspect.getsource(pipeline.bot)
    assert bot_src.index("DisconnectWatch(transport)") < bot_src.index("run_bot(")  # before the slow build


def test_bot_frees_the_slot_when_the_page_left_during_the_build(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from order_agent.heads.voice import pipeline

    transport = _FakeTransport()

    async def fake_create(runner_args, params):
        return transport

    async def fake_run_call(t, runner_args, left):
        await transport.fire("on_client_disconnected", object())  # the page leaves while the call is built
        assert left.gone

    monkeypatch.setattr(pipeline, "create_transport", fake_create)
    monkeypatch.setattr(pipeline, "run_call", fake_run_call)
    asyncio.run(pipeline.bot(SimpleNamespace(body=None, webrtc_connection=_FakeConnection())))
    assert not CALL_SLOT.busy


def test_bot_closes_the_connection_when_the_slot_is_busy(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from order_agent.heads.voice import pipeline

    async def fake_create(runner_args, params):
        return _FakeTransport()

    async def must_not_run(*args):
        raise AssertionError("a second call ran")

    monkeypatch.setattr(pipeline, "create_transport", fake_create)
    monkeypatch.setattr(pipeline, "run_call", must_not_run)
    connection = _FakeConnection()
    assert CALL_SLOT.try_acquire()
    try:
        asyncio.run(pipeline.bot(SimpleNamespace(body=None, webrtc_connection=connection)))
    finally:
        CALL_SLOT.release()
    assert connection.closed  # the losing page fails at once instead of waiting for a bot that never comes


def test_bot_busy_without_a_webrtc_connection_is_quiet(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from order_agent.heads.voice import pipeline

    async def fake_create(runner_args, params):
        return _FakeTransport()

    monkeypatch.setattr(pipeline, "create_transport", fake_create)
    assert CALL_SLOT.try_acquire()
    try:
        asyncio.run(pipeline.bot(SimpleNamespace(body=None)))  # the eval transport has no WebRTC connection
    finally:
        CALL_SLOT.release()


def test_start_body_over_16_kb_is_refused():
    """Final review (minor): /start reads the body itself, so it caps it."""
    huge = {"body": {"restaurant_id": "bundu_khan", "goal": {**_GOOD_GOAL, "what": "x" * 17000}}}
    response = TestClient(_echo_app()).post("/start", json=huge)
    assert response.status_code == 413
    assert response.json() == {"error": "bad_request", "message": "Request too large."}
    near = {"body": {"restaurant_id": "kfc", "pad": "x" * 15000}}
    assert TestClient(_echo_app()).post("/start", json=near).status_code == 400  # under the cap: read and checked


def test_start_refuses_a_stale_deliver_by_that_wrapped_to_tomorrow():
    from datetime import datetime

    stale = {"restaurant_id": "bundu_khan", "goal": {**_GOOD_GOAL, "deliver_by": "22:00"}}
    app = _echo_app(clock=lambda: datetime(2026, 12, 9, 22, 10))
    response = TestClient(app).post("/start", json={"body": stale})
    assert response.status_code == 400
    assert response.json() == {"error": "bad_request", "message": "That time has passed. Choose 22:55 or later."}
    app = _echo_app(clock=lambda: datetime(2026, 12, 9, 21, 0))
    assert TestClient(app).post("/start", json={"body": stale}).status_code == 200
