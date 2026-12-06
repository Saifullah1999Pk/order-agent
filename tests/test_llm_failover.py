"""When Gemini fails mid-call (daily quota spent, overloaded), the call carries on with a backup LLM.

Before (NOTES 2026-12-01 pre-mortem): a 429 after google-genai's own retries left Gemini "usable", so every
later turn failed the same way and the restaurant heard silence until the idle timeout. Now the bot's Gemini
gives up for the rest of the call after a failed request, Pipecat's failover switcher moves to Groq, and the
restaurant's last line is answered again by the backup. Scored runs keep the backup off (they measure Gemini).
"""

import asyncio

import pytest
from pathlib import Path

from pipecat.frames.frames import ErrorFrame, LLMContextFrame, LLMRunFrame, LLMTextFrame
from pipecat.pipeline.llm_switcher import LLMSwitcher
from pipecat.pipeline.service_switcher import ServiceSwitcherStrategyFailover
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.google.llm import GoogleLLMService
from pipecat.services.groq.llm import GroqLLMService
from pipecat.services.llm_service import LLMService
from pipecat.tests.utils import SleepFrame, run_test
from pipecat.utils.errors import ErrorCategory

from order_agent.config import Settings, load_settings
from order_agent.heads.voice.failover import GivesUpOnFailure, rerun_after_switch
from order_agent.heads.voice.llm_factory import build_bot_llm


def _settings(**kw):
    return Settings(**{"google_api_key": "g", "groq_api_key": "k", "backup_llm": "groq", **kw})  # off by default now


def test_with_a_groq_key_gemini_has_a_groq_backup():
    llm = build_bot_llm(_settings(), "be polite", gemini_model="gemini-3.5-flash-lite")
    assert isinstance(llm, LLMSwitcher) and isinstance(llm.strategy, ServiceSwitcherStrategyFailover)
    gemini, groq = llm.llms
    assert isinstance(gemini, GoogleLLMService) and isinstance(groq, GroqLLMService)
    assert gemini._settings.model == "gemini-3.5-flash-lite" and groq._settings.model == "qwen/qwen3.8-27b"
    assert groq._settings.system_instruction == "be polite" and groq.supports_developer_role is False
    # Groq free tier: 1000 output tokens a minute on qwen, counted from max_tokens (live 2026-12-04: 429 "Requested 1651")
    assert groq._settings.max_tokens == 250


def test_without_a_groq_key_or_with_the_backup_off_gemini_runs_alone():
    assert isinstance(build_bot_llm(Settings(google_api_key="g"), "x"), GoogleLLMService)
    assert isinstance(build_bot_llm(_settings(backup_llm="none"), "x"), GoogleLLMService)


def test_the_backup_setting_is_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "g")
    monkeypatch.setenv("ORDER_AGENT_BACKUP_LLM", "none")
    assert load_settings().backup_llm == "none"


def test_scored_runs_start_the_bot_without_the_backup(tmp_path):
    import run_suite

    class Expected:
        brief, call_time = "evals/briefs/happy_path.yaml", "2026-11-23T19:30:00"

    captured = {}
    real_popen = run_suite.subprocess.Popen
    run_suite.subprocess.Popen = lambda *a, **kw: captured.update(kw) or object()
    try:
        _, log = run_suite.start_bot("x", Expected, tmp_path, 7860)
        log.close()
    finally:
        run_suite.subprocess.Popen = real_popen
    assert captured["env"]["ORDER_AGENT_BACKUP_LLM"] == "none"


class FakeLLM(GivesUpOnFailure, LLMService):
    """Answers a context with `reply`, or fails it like a spent quota when `reply` is None."""

    def __init__(self, reply: str | None, **kw):
        super().__init__(**kw)
        self.reply = reply
        self.contexts = 0

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            self.contexts += 1
            if self.reply is None:
                await self.push_error("Unknown error occurred: 429 RESOURCE_EXHAUSTED", category=ErrorCategory.RATE_LIMIT)
            else:
                await self.push_frame(LLMTextFrame(self.reply))
        else:
            await self.push_frame(frame, direction)


async def test_a_failed_request_moves_the_call_to_the_backup_and_no_error_reaches_the_pipeline():
    primary, backup = FakeLLM(None), FakeLLM("Two chicken biryani, please.")
    switcher = LLMSwitcher(llms=[primary, backup], strategy_type=ServiceSwitcherStrategyFailover)
    context = LLMContext()
    down, up = await run_test(
        switcher,
        # the second request is the re-run, which comes after the switch (rerun_after_switch)
        frames_to_send=[LLMContextFrame(context), SleepFrame(0.2), LLMContextFrame(context)],
    )
    assert [f.text for f in down if isinstance(f, LLMTextFrame)] == ["Two chicken biryani, please."]
    assert not primary.is_usable and switcher.strategy.active_service is backup
    assert not any(isinstance(f, ErrorFrame) for f in up)  # absorbed: the call is not ended
    assert (primary.contexts, backup.contexts) == (1, 1)


async def test_an_error_from_our_own_tool_code_does_not_give_up_on_gemini():
    llm = FakeLLM("hi")
    await run_test(llm, frames_to_send=[])
    await llm.push_error("Error executing function call [add_item]: boom", category=ErrorCategory.APPLICATION)
    assert llm.is_usable


class FakeWorker:
    def __init__(self):
        self.queued = []

    async def queue_frames(self, frames):
        self.queued.extend(frames)


async def test_after_a_switch_the_restaurants_last_line_is_answered_again():
    worker = FakeWorker()
    await rerun_after_switch(worker)(None, object())
    assert len(worker.queued) == 1 and isinstance(worker.queued[0], LLMRunFrame)


async def test_the_bridge_hears_tool_calls_from_whichever_llm_is_answering():
    from tests.test_voice_bridge import FakeController, FakeEmitter, FakeRunner
    from order_agent.heads.voice.bridge import register_events

    primary, backup = FakeLLM("a"), FakeLLM("b")
    switcher = LLMSwitcher(llms=[primary, backup], strategy_type=ServiceSwitcherStrategyFailover)
    log = []
    register_events(FakeEmitter(), FakeEmitter(), FakeEmitter(), switcher, FakeController(log), FakeRunner(log))
    for llm in (primary, backup):
        await llm._call_event_handler("on_function_calls_started", [])
    for _ in range(20):  # the handlers run as tasks
        if len(log) == 2:
            break
        await asyncio.sleep(0.01)
    assert log == [("function_calls_started",), ("function_calls_started",)]


def test_the_pipeline_answers_again_after_a_failover():
    source = (Path(__file__).parent.parent / "order_agent" / "heads" / "voice" / "pipeline.py").read_text(encoding="utf-8")
    assert "attach_failover(llm, worker)" in source


async def test_attach_failover_registers_the_rerun_only_on_a_switcher():
    from order_agent.heads.voice.failover import attach_failover

    worker = FakeWorker()
    switcher = LLMSwitcher(llms=[FakeLLM("a"), FakeLLM("b")], strategy_type=ServiceSwitcherStrategyFailover)
    attach_failover(switcher, worker)
    assert len(switcher.strategy._event_handlers["on_service_switched"].handlers) == 1
    attach_failover(FakeLLM("a"), worker)  # a single LLM: nothing to do, no error


@pytest.mark.parametrize("message", [
    "Error during completion: tool call validation failed: parameters for tool add_item did not match schema: errors: [missing properties: 'quantity']",
    "Error code: 400 - {'error': {'message': 'Failed to call a function. Please adjust your prompt.', 'code': 'tool_use_failed'}}",
])
async def test_one_malformed_tool_call_is_a_bad_reply_not_a_broken_service(message):
    """Live 2026-12-04: Groq's server rejected one add_item call without a quantity (400, INVALID_REQUEST, which
    Pipecat counts as permanent) and the whole call ended. The empty turn is nudged and the model tries again."""
    llm = FakeLLM("hi")
    await run_test(llm, frames_to_send=[])
    await llm.push_error(message, category=ErrorCategory.INVALID_REQUEST)
    assert llm.is_usable
