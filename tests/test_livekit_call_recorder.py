"""voiceregress records live calls when ORDER_AGENT_RECORD_CALLS names a folder (it is not a dependency)."""

import asyncio
from pathlib import Path

from order_agent.config import Settings
from order_agent.heads.livekit import call_recorder


class Live:
    session = object()


class Call:
    inputs = {"job_id": "restaurant_order", "choice_id": "bundu_khan", "fields": {"what": "dinner"}}


def test_nothing_is_recorded_unless_asked(monkeypatch):
    seen = []
    monkeypatch.setattr(call_recorder, "_record", lambda: seen.append("loaded"))
    asyncio.run(call_recorder.start_recording(object(), Live(), Call(), Settings()))
    assert seen == []


def test_a_call_is_recorded_with_what_it_was_started_with(monkeypatch, tmp_path):
    seen = {}

    async def record(ctx, session, folder, **options):
        seen.update(ctx=ctx, session=session, folder=folder, **options)
        return folder

    monkeypatch.setattr(call_recorder, "_record", lambda: record)
    ctx = object()
    asyncio.run(call_recorder.start_recording(ctx, Live(), Call(), Settings(record_calls=tmp_path)))
    assert seen["ctx"] is ctx and seen["session"] is Live.session
    assert seen["folder"] == tmp_path
    assert seen["agent_name"] == "order-agent"
    assert seen["agent_inputs"] == Call.inputs


def test_without_voiceregress_the_call_goes_on(monkeypatch, tmp_path):
    from loguru import logger

    def missing():
        raise ImportError("No module named 'voiceregress'")

    monkeypatch.setattr(call_recorder, "_record", missing)
    said = []
    sink = logger.add(said.append, level="WARNING")
    try:
        asyncio.run(call_recorder.start_recording(object(), Live(), Call(), Settings(record_calls=tmp_path)))
    finally:
        logger.remove(sink)
    assert any("Not recording this call" in str(m) for m in said)


def test_the_version_is_looked_up_off_the_calls_event_loop(monkeypatch, tmp_path):
    import threading

    threads = []

    def version():
        threads.append(threading.current_thread())
        return "abc"

    async def record(ctx, session, folder, **options):
        return folder

    monkeypatch.setattr(call_recorder, "_version", version)
    monkeypatch.setattr(call_recorder, "_record", lambda: record)
    asyncio.run(call_recorder.start_recording(object(), Live(), Call(), Settings(record_calls=tmp_path)))
    assert threads and threads[0] is not threading.main_thread()  # git may take seconds; the call must not wait


def test_the_setting_is_read_from_the_environment(monkeypatch, tmp_path):
    from order_agent.config import load_settings

    monkeypatch.setenv("ORDER_AGENT_RECORD_CALLS", str(tmp_path))
    assert load_settings().record_calls == Path(tmp_path)


async def test_a_call_keeps_the_request_it_was_started_with(tmp_path):
    import json

    from test_livekit_server import FakeCtx, Rig, _metadata

    rig = Rig(tmp_path)
    metadata = _metadata()
    await rig.server.entrypoint(FakeCtx(metadata))
    [(_, call, _)] = rig.started
    sent = json.loads(metadata)
    assert call.inputs == {"job_id": sent["job_id"], "choice_id": sent["choice_id"], "fields": sent["fields"]}
