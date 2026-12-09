"""Every voice turn's latency (caller stops -> bot starts speaking) is logged and can be summarised (2026-12-04)."""

import asyncio
import inspect

from order_agent.heads.voice.latency import LINE, latency_observer, summary, turn_latencies


def test_logged_latencies_are_read_back_from_the_bot_log():
    log = "\n".join(["x | INFO | ... - " + LINE.format(v) for v in (2.314, 1.9, 3.05)] + ["other line"])
    assert turn_latencies(log) == [2.31, 1.9, 3.05]


def test_the_summary_gives_median_p90_and_worst():
    assert summary([2.0, 1.0, 3.0, 4.0]) == "median 2.50 s, p90 4.00 s, worst 4.00 s over 4 turns"
    assert summary([]) == "no turns measured"


def test_the_observer_logs_each_measured_turn():
    from loguru import logger

    seen = []
    sink = logger.add(lambda m: seen.append(m.record["message"]), level="INFO")
    try:
        observer = latency_observer()
        asyncio.run(observer._call_event_handler("on_latency_measured", 2.5))
    finally:
        logger.remove(sink)
    assert "Turn latency: 2.50s" in seen


def test_the_pipeline_attaches_the_latency_observer():
    from order_agent.heads.voice import pipeline

    assert "latency_observer()" in inspect.getsource(pipeline.run_call)
