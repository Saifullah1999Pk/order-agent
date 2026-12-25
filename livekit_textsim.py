"""One scored eval attempt of a restaurant scenario on the LiveKit stack, in text mode (spec 011, research R10, SC-001).

    uv run python livekit_textsim.py --scenario evals/scenarios/happy_path.yaml --out <attempt dir>
        [--simulator YAML] [--judge YAML]
    uv run python livekit_textsim.py --job help_line --choice bundu_khan --out <dir>
        --caller-lines "What BBQ do you have?|How much is the malai boti?|Do you have sushi?|Thanks, bye"

run_suite.py --stack livekit starts this once per attempt (a fresh process, as bot.py is for Pipecat runs), with the
same environment as the bot: ORDER_BRIEF, ORDER_CALL_TIME, ORDER_REPORTS_DIR (the attempt dir), ORDER_AGENT_ACK.

The agent is the restaurant job on LiveKit with no room, STT or TTS (order_agent/heads/livekit/textmode.py) and
Gemini through LiveKit's Google plugin (the same model choice as a live call). The simulated restaurant is Pipecat's
persona: the scenario's persona and goal in Pipecat's instruction template (EvalPersona), its LLM built from the same
simulator config, with the end_call tool and the same early-hang-up guard as Pipecat runs (evaltools/persona_guard).
The finished conversation is judged by Pipecat's EvalSimulationJudge, as a saved conversation file would be; the call
report is scored by run_suite with check_report_full and the settle_* rules, unchanged.

Writes into --out: the call report (the job writes it), conversation.json (Pipecat's format), eval.log (the run's
trace, with "persona: ended by ..." as Pipecat writes it) and result.json (what run_suite reads).

Scripted caller lines (spec 011 T085): with --caller-lines, any job of the registry (--job, default restaurant_order)
for one of its choices (--choice, e.g. a restaurant id) hears the given lines ("|" between them) one by one, each
after the agent's reply to the one before; no persona and no judge. The job's report is written as on a call (if
the lines run out before the call ends, the harness hangs up: call_dropped). result.json then has the job, choice,
how the call ended, the report's outcome and file name.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).parent.resolve()
CLOSING_REPLY_WAIT_S = 15.0  # as Pipecat: after the persona hangs up on its own line, the bot may still answer it
PERSONA_REPLY_TIMEOUT_S = 120.0
CALLER_LINE_REPLY_TIMEOUT_S = 60.0  # how long a scripted caller line waits for the agent's reply
RESPONSE_SETTLE_S = 0.5  # after a persona response ends, how long nothing more (a tool call, a follow-up) may come


@dataclass
class PersonaReply:
    text: str
    end_call: dict | None = None  # {"success", "reason"} when the persona hung up


async def converse(text_call, persona, *, max_turns: int, max_duration_s: float, max_silence_s: float,
                   log: Callable[[str], None], clock: Callable[[], float] = time.monotonic) -> str:
    """Let the persona answer each of the agent's turns until the call ends; how it ended (Pipecat's ended_by):
    end_call, bot, max_turns, max_duration or silence."""
    from order_agent.evaltools.persona_guard import bot_has_said_goodbye

    deadline = clock() + max_duration_s
    turns = 0
    log(f"persona: listening (up to {max_turns} turn(s), {max_duration_s:g}s, {max_silence_s:g}s of silence)")
    while True:
        remaining = deadline - clock()
        if remaining <= 0:
            return _ended("max_duration", turns, log)
        turn = await text_call.next_turn(timeout=min(max_silence_s, remaining))
        if turn is None:
            if text_call.ended:
                return _ended("bot", turns, log)
            return _ended("max_duration" if clock() >= deadline else "silence", turns, log)
        log(f"bot: {turn.text!r}")
        reply = await persona.reply(turn.text, bot_has_said_goodbye(text_call.conversation))
        if reply.text:
            turns += 1
            log(f"send: {reply.text!r} (persona, text)")
            text_call.send(reply.text)
        if reply.end_call is not None:
            if reply.text:  # the agent still gets its closing turn
                closing = await text_call.next_turn(timeout=CLOSING_REPLY_WAIT_S)
                if closing is not None:
                    log(f"bot: {closing.text!r}")
            return _ended("end_call", turns, log)
        if turns >= max_turns:
            return _ended("max_turns", turns, log)


async def play_lines(text_call, lines: list[str], *, log: Callable[[str], None],
                     reply_timeout: float = CALLER_LINE_REPLY_TIMEOUT_S, opens_at_once: bool = False) -> str:
    """Say each caller line after the agent's reply to the one before; how the call ended: "bot" (the job ended it)
    or "caller_lines" (the lines ran out first). ``opens_at_once``: the agent greets the moment the call opens (talk
    to order), so its greeting is heard before the first line."""
    if opens_at_once:
        turn = await text_call.next_turn(timeout=reply_timeout)
        if turn is not None:
            log(f"bot: {turn.text!r}")
    for line in lines:
        if text_call.ended:
            break
        log(f"caller: {line!r}")
        text_call.send(line)
        turn = await text_call.next_turn(timeout=reply_timeout)
        if turn is not None:
            log(f"bot: {turn.text!r}")
    if not text_call.ended:  # the agent's last reply may still be ending the call
        turn = await text_call.next_turn(timeout=CLOSING_REPLY_WAIT_S)
        if turn is not None:
            log(f"bot: {turn.text!r}")
    how = "bot" if text_call.ended else "caller_lines"
    log(f"caller lines: ended by {how}")
    return how


class AcceptingCart:
    """Talk to order in text mode (spec 015): a website cart that adds every order it gets, and keeps them."""

    def __init__(self) -> None:
        self.orders: list = []

    async def submit(self, order):
        from order_agent.jobs.capabilities.base import SubmitResult

        self.orders.append(order)
        return SubmitResult.added()


async def run_lines(args: argparse.Namespace) -> int:
    """The scripted caller-lines mode: one call of ``args.job`` for ``args.choice`` on LiveKit in text mode."""
    from loguru import logger

    from order_agent.config import load_settings
    from order_agent.controller.session import CallSession
    from order_agent.heads.livekit.session_factory import build_llm, choose_model
    from order_agent.heads.livekit.textmode import TextCall
    from order_agent.heads.shared.call_request import karachi_now
    from order_agent.jobs.registry import JobRegistry

    out = Path(args.out or f"reports/lines-{args.job}-{time.strftime('%Y%m%d-%H%M%S')}")
    out.mkdir(parents=True, exist_ok=True)
    trace: list[str] = []

    def log(line: str) -> None:
        trace.append(line)
        logger.info(f"lines: {line}")

    result: dict = {"job": args.job, "choice": args.choice, "ended_by": "error", "outcome": None, "report": None,
                    "error": None}
    text_call = session = cart = None
    try:
        settings = load_settings()
        now = karachi_now()
        registry = JobRegistry()
        defaults = registry.descriptor(args.job).page_data(now).get("defaults", {}).get(args.choice, {})
        request = registry.parse_request({"job_id": args.job, "choice_id": args.choice, "fields": defaults}, now)
        cart = AcceptingCart() if args.job == "talk_to_order" else None
        view = {"connector": cart} if cart is not None else None
        session = CallSession(registry.create(request, now, view), reports_dir=out, now=now)
        model = await choose_model(settings)
        logger.info(f"Using gemini model {model}")
        text_call = TextCall(session, build_llm(settings, model), acknowledge=settings.acknowledge == "on")
        await text_call.start()
        _log_llm_usage(text_call.session)
        lines = [line.strip() for line in args.caller_lines.split("|") if line.strip()]
        opening = session.job.opening
        result["ended_by"] = await play_lines(text_call, lines, log=log,
                                              opens_at_once=opening is not None and opening.wait_secs == 0)
    except Exception as exc:  # noqa: BLE001 - recorded as the harness error
        _failed(result, exc, log)
    finally:
        if text_call is not None:
            try:
                await text_call.close()
            except Exception:  # noqa: BLE001
                logger.exception("Could not close the text call")
    if session is not None and session.report is not None:
        result.update(outcome=session.report.outcome, report=session.report_path.name)
    if args.job == "talk_to_order":
        result["cart"] = [order.payload() for order in cart.orders] if cart is not None else []
    conversation = text_call.conversation if text_call is not None else []
    (out / "conversation.json").write_text(json.dumps(conversation, indent=2) + "\n", encoding="utf-8")
    (out / "eval.log").write_text("\n".join(trace) + "\n", encoding="utf-8")
    (out / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 0


def _ended(how: str, turns: int, log: Callable[[str], None]) -> str:
    log(f"persona: ended by {how} after {turns} turn(s)")
    return how


class PipecatPersona:
    """Pipecat's simulated caller (EvalPersona) in a small pipeline of its own: its LLM, a collector, and the
    assistant aggregator that keeps its context. ``reply`` hands it the agent's turn and returns its answer."""

    def __init__(self, scenario, log: Callable[[str], None]) -> None:
        from pipecat.evals.persona import EvalPersona
        from pipecat.evals.services import llm_service_from_config

        self._log = log
        llm = llm_service_from_config(scenario.simulator, where="simulator")
        self.persona = EvalPersona(scenario.persona, scenario.goal, llm)
        self.persona.on_end_call(self._on_end_call)
        self._texts: list[str] = []
        self._responding = False
        self._pending_calls = 0
        self._more = False  # a refused end_call asked for another response
        self._last_activity = 0.0
        self._ended: dict | None = None
        self._refusals = 0
        self._goodbye = False
        self.error: str | None = None
        self._worker = None
        self._runner_task: asyncio.Task | None = None

    async def start(self) -> None:
        from pipecat.frames.frames import (FunctionCallResultFrame, FunctionCallsStartedFrame, LLMFullResponseEndFrame,
                                           LLMFullResponseStartFrame, LLMTextFrame, LLMUpdateSettingsFrame)
        from pipecat.pipeline.pipeline import Pipeline
        from pipecat.pipeline.worker import PipelineParams, PipelineWorker
        from pipecat.processors.aggregators.llm_response_universal import LLMAssistantAggregator
        from pipecat.processors.frame_processor import FrameProcessor
        from pipecat.services.settings import LLMSettings
        from pipecat.workers.runner import WorkerRunner

        outer = self

        class Collector(FrameProcessor):
            async def process_frame(self, frame, direction):
                await super().process_frame(frame, direction)
                outer._last_activity = time.monotonic()
                if isinstance(frame, LLMFullResponseStartFrame):
                    outer._responding, outer._more = True, False
                elif isinstance(frame, LLMTextFrame):
                    outer._texts.append(frame.text)
                elif isinstance(frame, LLMFullResponseEndFrame):
                    outer._responding = False
                elif isinstance(frame, FunctionCallsStartedFrame):
                    outer._pending_calls += len(frame.function_calls)
                elif isinstance(frame, FunctionCallResultFrame):
                    outer._pending_calls = max(0, outer._pending_calls - 1)
                await self.push_frame(frame, direction)

        self._worker = PipelineWorker(
            Pipeline([self.persona.llm, Collector(), LLMAssistantAggregator(self.persona.context)]),
            params=PipelineParams(), enable_rtvi=False, cancel_on_idle_timeout=False,
        )

        @self._worker.event_handler("on_pipeline_error")
        async def _on_error(_worker, frame):
            self.error = str(frame.error)
            self._log(f"error: harness pipeline: {frame.error}")

        await self._worker.queue_frame(LLMUpdateSettingsFrame(delta=LLMSettings(system_instruction=self.persona.instruction)))
        runner = WorkerRunner()
        await runner.add_workers(self._worker)
        self._runner_task = asyncio.create_task(runner.run())

    async def reply(self, bot_text: str, bot_said_goodbye: bool) -> PersonaReply:
        self._goodbye = bot_said_goodbye
        frame = self.persona.hear({"type": "llm_response", "text": bot_text})
        if frame is None:
            return PersonaReply("", self._ended)
        self._texts, self._responding, self._more = [], True, False
        self._last_activity = time.monotonic()
        await self._worker.queue_frame(frame)
        give_up = time.monotonic() + PERSONA_REPLY_TIMEOUT_S
        while True:
            await asyncio.sleep(0.1)
            if self.error is not None:
                raise RuntimeError(f"persona LLM failed: {self.error}")
            busy = self._responding or self._pending_calls or self._more
            if not busy and time.monotonic() - self._last_activity >= RESPONSE_SETTLE_S:
                break
            if time.monotonic() > give_up:
                raise TimeoutError(f"the persona LLM did not answer within {PERSONA_REPLY_TIMEOUT_S:g} s")
        return PersonaReply("".join(self._texts).strip(), self._ended)

    async def _on_end_call(self, params) -> None:
        """Pipecat's end_call handler with persona_guard's rule: refused (at most MAX_REFUSALS times) while the
        agent's last line has no goodbye."""
        from pipecat.frames.frames import FunctionCallResultProperties

        from order_agent.evaltools.persona_guard import KEEP_GOING, MAX_REFUSALS

        if not self._goodbye and self._refusals < MAX_REFUSALS:
            self._refusals += 1
            self._more = True
            self._log(f"persona_guard: refused the simulated restaurant's end_call before the bot said goodbye "
                      f"({self._refusals}/{MAX_REFUSALS})")
            await params.result_callback({"status": "not ended", "message": KEEP_GOING},
                                         properties=FunctionCallResultProperties(run_llm=True))
            return
        arguments = params.arguments or {}
        self._ended = {"success": bool(arguments.get("success", False)), "reason": str(arguments.get("reason", ""))}
        await params.result_callback({"status": "call ended"}, properties=FunctionCallResultProperties(run_llm=False))
        self.persona.hang_up()

    async def close(self) -> None:
        if self._worker is not None:
            await self._worker.cancel()
        if self._runner_task is not None:
            await asyncio.gather(self._runner_task, return_exceptions=True)


async def judge_conversation(scenario, conversation: list[dict], log: Callable[[str], None]) -> dict:
    """Pipecat's EvalSimulationJudge on the saved conversation: the goal and the judged metrics."""
    from pipecat.evals.simulation_judge import EvalSimulationJudge

    measured = [m.name for m in scenario.metrics if m.measure is not None]
    if measured:
        log(f"measure: {', '.join(measured)} not measured in LiveKit text mode (left out)")
    judgement = await EvalSimulationJudge(scenario).judge(conversation)
    goal = judgement.goal
    out = {
        "succeeded": goal.verdict == "yes",
        "reason": goal.reason,
        "error": None,
        "failure_kind": None,
        "metrics": [
            {"name": m.name, "score": m.score, "passed": m.passed, "reason": m.reason,
             "verdicts": [{"reason": v.reason} for v in m.verdicts]}
            for m in judgement.metrics
        ],
    }
    if goal.verdict == "none":
        log(f"judge: no verdict on the goal: {goal.reason}")
        out.update(error=goal.reason, failure_kind="judge_no_verdict")
    else:
        log(f"judge: goal {'achieved' if out['succeeded'] else 'not achieved'}: {goal.reason}")
    return out


def _log_llm_usage(session) -> None:
    """One "prompt tokens:" line per agent LLM request, the line run_suite counts requests by."""
    from livekit.agents.metrics import LLMMetrics
    from loguru import logger

    def on_metrics(ev) -> None:
        m = getattr(ev, "metrics", None)
        if isinstance(m, LLMMetrics):
            logger.debug(f"LiveKit LLM usage, prompt tokens: {m.prompt_tokens}, completion tokens: {m.completion_tokens}")

    session.on("metrics_collected", on_metrics)


async def run(args: argparse.Namespace) -> int:
    if getattr(args, "caller_lines", None):
        return await run_lines(args)
    from loguru import logger
    from pipecat.evals.scenario import EvalScenarioFile

    from order_agent.config import load_settings
    from order_agent.evaltools.eval_config import apply_eval_configs
    from order_agent.heads.livekit.session_factory import build_llm, choose_model
    from order_agent.heads.livekit.textmode import TextCall
    from order_agent.heads.shared.call_request import settings_brief
    from order_agent.jobs.restaurant_order.call import CallController

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    trace: list[str] = []

    def log(line: str) -> None:
        trace.append(line)
        logger.info(f"eval: {line}")

    result: dict = {"succeeded": False, "reason": "", "error": None, "failure_kind": None, "metrics": [],
                    "ended_by": "error"}
    text_call = persona = None
    try:
        scenario = list(EvalScenarioFile.load(Path(args.scenario)))[0]
        scenario = apply_eval_configs(scenario, args.simulator, args.judge)
        settings = load_settings()
        controller = CallController(settings_brief(settings), reports_dir=out)
        model = await choose_model(settings)
        logger.info(f"Using gemini model {model}")
        text_call = TextCall(controller, build_llm(settings, model), acknowledge=settings.acknowledge == "on")
        persona = PipecatPersona(scenario, log)
        await persona.start()
        await text_call.start()
        _log_llm_usage(text_call.session)
        result["ended_by"] = await converse(
            text_call, persona, max_turns=scenario.max_turns, max_duration_s=scenario.max_duration_s,
            max_silence_s=scenario.max_silence_s, log=log)
    except Exception as exc:  # noqa: BLE001 - recorded as the harness error, classified by run_suite
        _failed(result, exc, log)
    finally:
        if text_call is not None:  # the one close: the caller hangs up (call_dropped unless the job wrote its report)
            try:
                await text_call.close()
            except Exception:  # noqa: BLE001
                logger.exception("Could not close the text call")
        if persona is not None:
            await persona.close()
    if result["error"] is None and text_call is not None:
        try:
            result.update(await judge_conversation(scenario, text_call.conversation, log))
        except Exception as exc:  # noqa: BLE001
            _failed(result, exc, log)
    conversation = text_call.conversation if text_call is not None else []
    result.update(conversation=conversation, debug_log=trace)
    (out / "conversation.json").write_text(json.dumps(conversation, indent=2) + "\n", encoding="utf-8")
    (out / "eval.log").write_text("\n".join(trace) + "\n", encoding="utf-8")
    (out / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 0


def _failed(result: dict, exc: BaseException, log: Callable[[str], None]) -> None:
    """The run's harness error (run_suite classifies it: a 429 in it is a quota error)."""
    from loguru import logger

    logger.error("".join(traceback.format_exception(exc)))
    text = f"{type(exc).__name__}: {exc}"
    result.update(error=text, reason=text)
    log(f"error: {text}")


class _Parser(argparse.ArgumentParser):
    """Either a scored scenario (--scenario) or scripted caller lines (--caller-lines with --choice), never both."""

    def parse_args(self, args=None, namespace=None):  # noqa: D102
        parsed = super().parse_args(args, namespace)
        if parsed.caller_lines and parsed.scenario:
            self.error("--scenario and --caller-lines cannot be used together")
        if parsed.caller_lines and not parsed.choice:
            self.error("--caller-lines needs --choice (e.g. a restaurant id)")
        if not parsed.caller_lines and not parsed.scenario:
            self.error("give --scenario, or --caller-lines with --choice")
        if parsed.scenario and not parsed.out:
            self.error("--scenario needs --out")
        return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(description=__doc__.splitlines()[0])
    parser.add_argument("--scenario", help="scenario YAML (evals/scenarios/NAME.yaml)")
    parser.add_argument("--out", help="the attempt folder (report, conversation.json, result.json); caller-lines mode "
                                     "default: reports/lines-<job>-<time>")
    parser.add_argument("--simulator", metavar="YAML", help="persona LLM config instead of the scenario's")
    parser.add_argument("--judge", metavar="YAML", help="judge config instead of the scenario's")
    parser.add_argument("--job", default="restaurant_order", help="caller-lines mode: the job (e.g. help_line)")
    parser.add_argument("--choice", help="caller-lines mode: the job's choice (e.g. a restaurant id)")
    parser.add_argument("--caller-lines", metavar="LINES", help='caller-lines mode: the caller\'s lines, "|" between them')
    return parser


def main() -> int:
    from dotenv import load_dotenv

    load_dotenv()
    return asyncio.run(run(build_parser().parse_args()))


if __name__ == "__main__":
    sys.exit(main())
