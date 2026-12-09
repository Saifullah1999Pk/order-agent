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
