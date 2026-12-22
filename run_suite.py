"""Run the restaurant eval scenarios against a fresh bot per attempt.

    PYTHONIOENCODING=utf-8 uv run python run_suite.py [--only NAME[,NAME]] [--attempts 3] [--sleep 20] [--audio]

Uses Pipecat's Python API (EvalScenarioFile / EvalSession) rather than the `pipecat eval run` CLI:
the result object carries the judge verdict, harness errors and per-metric judge lines (needed to
spot quota errors hidden in a PASS/FAIL run) and the conversation, with no output parsing.
All decisions live in order_agent/evaltools/suite.py; this file is orchestration only.

--stack livekit runs each attempt on the LiveKit stack in text mode instead (spec 011, research R10): a fresh
livekit_textsim.py process per attempt plays the same persona, writes the same files, and is scored by the same code.

--audio runs the scenarios in audio mode (the simulated restaurant is spoken and the bot's speech is
transcribed) and also records the conversation audio (EvalSessionParams.record_path).
"""

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from dotenv import load_dotenv
from loguru import logger

from order_agent.evaltools.eval_config import apply_eval_configs, audio_scenario, load_judge_config, load_simulator_config
from order_agent.evaltools.preflight import ollama_up, preflight_message, warm_ollama
from order_agent.model.report import CallReport
from order_agent.evaltools import persona_guard
from order_agent.heads.voice.latency import summary as latency_summary
from order_agent.heads.voice.latency import turn_latencies
from order_agent.evaltools.suite import (
    Expected,
    ScenarioResult,
    downgrade_for_bot_quota,
    retry_for_quota,
    DAILY_QUOTA_NOTE,
    daily_quota_hit,
    check_report_full,
    classify_error,
    classify_result,
    count_requests,
    final_status,
    load_expected,
    render_summary,
    rescore_run,
    harness_status_with_report,
    scenario_outcome,
    conduct_passed,
    bot_said_goodbye,
    persona_hung_up,
    settle_simulator_faults,
    valid_totals,
    settle_status,
    stop_process,
)

ROOT = Path(__file__).parent.resolve()
# Simulated scenarios (an LLM plays the restaurant) by default; --scripted runs evals/scripted instead: fixed restaurant
# lines with checks on the bot's tool calls and replies, no simulator and no judge (research 2026-12-03).
SCENARIO_DIR = ROOT / "evals" / "scenarios"
SCRIPTED = False
READY_TIMEOUT_S = 150
TEXTSIM = ROOT / "livekit_textsim.py"
TEXTSIM_GRACE_S = 300  # on top of the scenario's own time limit: the judge's throttled questions take minutes
REPORT_WAIT_S = 15


def port_free(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) != 0


def pick_port() -> int:
    for port in (7860, 7861):
        if port_free(port):
            return port
    raise RuntimeError("ports 7860 and 7861 are both in use by other processes")


def wait_ready(port: int, proc: subprocess.Popen) -> bool:
    deadline = time.monotonic() + READY_TIMEOUT_S
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(f"http://localhost:{port}/client/", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(1)
    return False


def bot_env(expected: Expected, attempt_dir: Path) -> dict:
    """The environment the bot (or the LiveKit text-mode harness) runs with for one attempt."""
    env = dict(os.environ)
    env.update(
        ORDER_BRIEF=expected.brief,
        ORDER_CALL_TIME=expected.call_time,
        ORDER_REPORTS_DIR=str(attempt_dir),
        PYTHONIOENCODING="utf-8",
        ORDER_AGENT_BACKUP_LLM="none",  # scored runs measure Gemini; a quota stop must stay visible
        # The spoken "Okay." is presentation, not a decision: off unless asked, so scored runs stay comparable.
        ORDER_AGENT_ACK=os.environ.get("ORDER_AGENT_ACK", "off"),
    )
    return env


def start_bot(name: str, expected: Expected, attempt_dir: Path, port: int):
    env = bot_env(expected, attempt_dir)
    log = open(attempt_dir / "bot.log", "wb")
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "bot.py"), "--port", str(port)],
        cwd=ROOT,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    return proc, log


def stop_bot(proc: subprocess.Popen, log, port: int) -> str | None:
    """Stop only the bot this run started (whole process tree); error text if the port stays held."""
    try:
        return stop_process(proc, port, port_free)
    finally:
        log.close()


def newest_report(attempt_dir: Path) -> Path | None:
    deadline = time.monotonic() + REPORT_WAIT_S
    while True:
        files = sorted(attempt_dir.glob("[0-9]*-[0-9]*.json"))
        if files or time.monotonic() >= deadline:
            return files[-1] if files else None
        time.sleep(0.5)


async def run_eval(name: str, port: int, attempt_dir: Path, audio: bool, simulator: str | None = None, judge: str | None = None):
    from pipecat.evals.scenario import EvalScenarioFile
    from pipecat.evals.session import EvalSession, EvalSessionParams

    scenario = list(EvalScenarioFile.load(SCENARIO_DIR / f"{name}.yaml"))[0]
    scenario = apply_eval_configs(scenario, simulator, judge)
    record = str(attempt_dir / "audio.wav") if audio else None
    if audio:
        # Real audio mode: the simulated restaurant is spoken with Kokoro TTS and the bot's audio is
        # transcribed with Whisper (both local), instead of text in / text out.
        scenario = audio_scenario(scenario)
    params = EvalSessionParams(record_path=record)
    persona_guard.install()  # the simulated restaurant may not hang up before the bot says goodbye (harness only)
    session = EvalSession.from_scenario(scenario, f"ws://localhost:{port}/ws", params=params)
    result = await session.run()
    if getattr(result, "debug_log", None):
        (attempt_dir / "eval.log").write_text("\n".join(result.debug_log) + "\n", encoding="utf-8")
    (attempt_dir / "conversation.json").write_text(
        json.dumps(getattr(result, "conversation", []), indent=2) + "\n", encoding="utf-8"
    )
    return result


def judge_text(result) -> str:
    if not hasattr(result, "succeeded"):  # a scripted run: its expectations, no judge
        lines = [f"script: {'passed' if result.passed else 'failed'}"] + [f"failed: {f.reason}" for f in getattr(result, "failures", [])]
        return "\n".join(lines)
    lines = [f"goal: {'met' if result.succeeded else 'not met'}: {result.reason}"]
    lines += [f"metric {m.name}: {m.score} passed={m.passed}" for m in result.metrics]
    if result.error:
        lines.append(f"error: {result.error}")
    return "\n".join(lines)


def run_attempt(name: str, attempt: int, expected: Expected, run_dir: Path, audio: bool, simulator: str | None = None, judge: str | None = None, stack: str = "pipecat") -> ScenarioResult:
    stop_errors: list[str] = []
    if stack == "livekit":
        result = _run_livekit_attempt(name, attempt, expected, run_dir, stop_errors, simulator, judge)
    else:
        result = _run_attempt(name, attempt, expected, run_dir, audio, stop_errors, simulator, judge)
    if stop_errors:
        result.notes.append(stop_errors[0])
        result.violations = result.violations + stop_errors
        result.status = "error"
    return result


def _run_attempt(
    name: str, attempt: int, expected: Expected, run_dir: Path, audio: bool, stop_errors: list[str],
    simulator: str | None = None, judge: str | None = None,
) -> ScenarioResult:
    attempt_dir = run_dir / name / f"attempt-{attempt}"
    attempt_dir.mkdir(parents=True, exist_ok=True)
    notes: list[str] = []
    proc = log = None
    port = 0
    try:
        port = pick_port()
        proc, log = start_bot(name, expected, attempt_dir, port)
        if not wait_ready(port, proc):
            return ScenarioResult(name, "error", None, ["bot did not become ready"], None, None, attempt, notes)
        try:
            result = asyncio.run(run_eval(name, port, attempt_dir, audio, simulator, judge))
        except Exception as exc:  # noqa: BLE001
            (attempt_dir / "exception.txt").write_text(repr(exc), encoding="utf-8")
            return ScenarioResult(name, classify_error(exc), None, [f"{type(exc).__name__}: {exc}"][:1], None, None, attempt, notes)
        report_file = newest_report(attempt_dir)  # the bot writes it when the client disconnects
    finally:
        if proc is not None:
            err = stop_bot(proc, log, port)
            if err:
                stop_errors.append(err)

    return _score(name, attempt, expected, attempt_dir, result, report_file, audio)


def _score(name: str, attempt: int, expected: Expected, attempt_dir: Path, result, report_file: Path | None, audio: bool) -> ScenarioResult:
    """One finished attempt scored from the harness result, the call report and bot.log (both stacks)."""
    notes: list[str] = []
    bot_log = (attempt_dir / "bot.log").read_text(encoding="utf-8", errors="replace")
    if audio:  # per-turn wait for the bot (caller stops -> bot speaks), logged by the voice head's latency observer
        notes.append(f"latency: {latency_summary(turn_latencies(bot_log))}")
    requests = count_requests(bot_log, getattr(result, "conversation", None) or [])
    (attempt_dir / "judge.txt").write_text(judge_text(result) + "\n", encoding="utf-8")

    harness = classify_result(result)
    if harness is not None:
        notes.append(f"harness: {result.error or 'quota string in judge/persona output'}"[:200])
        if report_file is not None and harness == "quota_error":
            rep = CallReport.model_validate_json(report_file.read_text(encoding="utf-8"))
            if harness_status_with_report(harness, rep, expected) == "fail":
                violations = check_report_full(rep, expected).violations
                return ScenarioResult(name, "fail", None, violations, report_file, requests, attempt, notes)
        return ScenarioResult(name, harness, None, [], report_file, requests, attempt, notes)
    if report_file is None:
        status = "error"
        if downgrade_for_bot_quota("error", [], None, bot_log):
            status = "quota_error"
            notes.append("bot LLM hit 429/503 (see bot.log); no report")
            if daily_quota_hit(bot_log):
                notes.append(DAILY_QUOTA_NOTE)
        return ScenarioResult(name, status, result.passed, ["no call report was written"], None, requests, attempt, notes)

    report = CallReport.model_validate_json(report_file.read_text(encoding="utf-8"))
    checked = check_report_full(report, expected)
    status = final_status(result.passed, checked.violations)
    if SCRIPTED:  # no simulator to blame: a scripted run is its expectations plus the end-state checks
        notes += [f"script: {f.reason}"[:200] for f in getattr(result, "failures", [])][:5]
    else:
        conduct = conduct_passed((m.name, m.passed) for m in getattr(result, "metrics", []))
        status, report_notes = settle_status(status, report, checked, expected, valid_totals(name, report, expected, SCENARIO_DIR), conduct)
        notes += report_notes
        status, fault_notes = settle_simulator_faults(  # spec 007: clear simulator faults
            status, report, checked, conduct_ok=conduct,
            persona_hung_up=persona_hung_up("\n".join(getattr(result, "debug_log", None) or [])),
            bot_said_goodbye=bot_said_goodbye(getattr(result, "conversation", None) or []),
        )
        notes += fault_notes
    if downgrade_for_bot_quota(status, checked.violations, report.outcome, bot_log, report.quoted_total_pkr):
        notes.append("bot LLM hit 429/503 (see bot.log) and the call did not complete: recorded as quota_error")
        if daily_quota_hit(bot_log):
            notes.append(DAILY_QUOTA_NOTE)
        status = "quota_error"
    return ScenarioResult(name, status, result.passed, checked.violations, report_file, requests, attempt, notes)


def start_textsim(name: str, expected: Expected, attempt_dir: Path, simulator: str | None, judge: str | None):
    """livekit_textsim.py for one attempt, with the bot's environment; its log is the attempt's bot.log."""
    cmd = [sys.executable, str(TEXTSIM), "--scenario", str(SCENARIO_DIR / f"{name}.yaml"), "--out", str(attempt_dir)]
    if simulator:
        cmd += ["--simulator", simulator]
    if judge:
        cmd += ["--judge", judge]
    log = open(attempt_dir / "bot.log", "wb")
    proc = subprocess.Popen(cmd, cwd=ROOT, env=bot_env(expected, attempt_dir), stdout=log, stderr=subprocess.STDOUT)
    return proc, log


def textsim_result(data: dict) -> SimpleNamespace:
    """result.json as the object the Pipecat path scores (EvalSimulationResult's fields that run_suite reads)."""
    metrics = [
        SimpleNamespace(name=m.get("name"), score=m.get("score"), passed=bool(m.get("passed")), reason=m.get("reason"),
                        verdicts=[SimpleNamespace(reason=v.get("reason")) for v in m.get("verdicts") or []])
        for m in data.get("metrics") or []
    ]
    succeeded, error = bool(data.get("succeeded")), data.get("error")
    return SimpleNamespace(
        succeeded=succeeded, reason=data.get("reason") or "", error=error, failure_kind=data.get("failure_kind"),
        metrics=metrics, passed=error is None and succeeded and all(m.passed for m in metrics),
        conversation=data.get("conversation") or [], debug_log=data.get("debug_log") or [],
        ended_by=data.get("ended_by"),
    )


def _run_livekit_attempt(
    name: str, attempt: int, expected: Expected, run_dir: Path, stop_errors: list[str],
    simulator: str | None = None, judge: str | None = None,
) -> ScenarioResult:
    attempt_dir = run_dir / name / f"attempt-{attempt}"
    attempt_dir.mkdir(parents=True, exist_ok=True)
    proc, log = start_textsim(name, expected, attempt_dir, simulator, judge)
    try:
        try:
            proc.wait(timeout=_scenario_seconds(name) + TEXTSIM_GRACE_S)
        except subprocess.TimeoutExpired:
            stop_process(proc, 0, lambda _port: True)
            return ScenarioResult(name, "error", None, ["the text-mode harness did not finish in time"], None, None, attempt, [])
    finally:
        log.close()
    result_file = attempt_dir / "result.json"
    if not result_file.exists():
        return ScenarioResult(name, "error", None, ["the text-mode harness wrote no result (see bot.log)"], None, None, attempt, [])
    result = textsim_result(json.loads(result_file.read_text(encoding="utf-8")))
    (attempt_dir / "conversation.json").write_text(json.dumps(result.conversation, indent=2) + "\n", encoding="utf-8")
    if result.debug_log:
        (attempt_dir / "eval.log").write_text("\n".join(result.debug_log) + "\n", encoding="utf-8")
    reports = sorted(attempt_dir.glob("[0-9]*-[0-9]*.json"))
    return _score(name, attempt, expected, attempt_dir, result, reports[-1] if reports else None, False)


def _scenario_seconds(name: str) -> float:
    """The scenario's max_duration_s (Pipecat's default 300 s when the file does not say)."""
    import yaml

    class _Loader(yaml.SafeLoader):
        pass

    _Loader.add_constructor("!include", lambda loader, node: None)
    try:
        data = yaml.load((SCENARIO_DIR / f"{name}.yaml").read_text(encoding="utf-8"), Loader=_Loader) or {}
        return float(data.get("max_duration_s") or 300)
    except (OSError, ValueError, yaml.YAMLError):
        return 300.0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", help="scenario name (comma-separated for several)")
    parser.add_argument("--audio", action="store_true", help="audio mode: the simulated restaurant speaks (Kokoro) and the bot is transcribed (Whisper)")
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--scripted", action="store_true",
                        help="run the scripted scenarios in evals/scripted (fixed restaurant lines, no simulator, no judge)")
    parser.add_argument("--quota-retries", type=int, default=1,
                        help="per scenario: re-run an attempt stopped by the bot LLM's rate limit instead of scoring it (default 1)")
    parser.add_argument("--quota-pause", type=float, default=65.0, help="seconds to wait before such a re-run (default 65)")
    parser.add_argument("--sleep", type=float, default=20.0, help="seconds between attempts and scenarios")
    parser.add_argument("--simulator", metavar="YAML", help="persona LLM config to use instead of evals/simulator.yaml (e.g. evals/simulator-gemini.yaml or evals/simulator-groq.yaml if you have no Ollama)")
    parser.add_argument("--judge", metavar="YAML", help="judge config to use instead of evals/judge.yaml (e.g. evals/judge-ollama.yaml)")
    parser.add_argument("--stack", choices=("pipecat", "livekit"), default="pipecat",
                        help="pipecat (default): bot.py per attempt; livekit: the LiveKit head in text mode (livekit_textsim.py)")
    parser.add_argument("--rescore", metavar="RESULTS_DIR", help="re-classify the saved attempts of a results directory (no new runs) and rewrite its summary.md")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    os.chdir(ROOT)
    if args.rescore:
        run_dir = Path(args.rescore).resolve()
        res = rescore_run(run_dir, load_expected(ROOT / "evals" / "expected.yaml"), args.attempts)
        (run_dir / "summary.md").write_text(render_summary(run_dir.name + " (rescored)", res, args.attempts), encoding="utf-8")
        for n, rs in res.items():
            print(f"[{n}] {scenario_outcome(rs, args.attempts)[1]}")
        print(f"summary: {run_dir / 'summary.md'}")
        return 0
    load_dotenv()
    logger.remove()
    logger.add(sys.stderr, level="WARNING")  # keep the harness's DEBUG chatter out of the console
    if args.stack == "livekit" and (args.audio or args.scripted):
        parser.error("--stack livekit runs simulated scenarios in text mode only (no --audio or --scripted)")
    global SCENARIO_DIR, SCRIPTED
    if args.scripted:
        SCENARIO_DIR, SCRIPTED = ROOT / "evals" / "scripted", True
    expectations = load_expected(SCENARIO_DIR.parent / ("scripted/expected.yaml" if SCRIPTED else "expected.yaml"))
    names = args.only.split(",") if args.only else list(expectations)
    unknown = [n for n in names if n not in expectations]
    if unknown:
        parser.error(f"unknown scenario(s): {unknown}")

    # Fail fast, before any bot starts: the config files must exist and parse, and Ollama must be up if used.
    try:
        if args.simulator:
            load_simulator_config(args.simulator)
        if args.judge:
            load_judge_config(args.judge)
        from pipecat.evals.scenario import EvalScenarioFile

        for n in names:
            sc = apply_eval_configs(
                list(EvalScenarioFile.load(SCENARIO_DIR / f"{n}.yaml"))[0], args.simulator, args.judge
            )
            problem = preflight_message(getattr(sc, "simulator", None) or {}, getattr(sc, "judge", None) or {}, os.environ, ollama_up)
            if problem:
                parser.exit(2, f"error: {problem}\n")
            warm_ollama(getattr(sc, "simulator", None) or {}, getattr(sc, "judge", None) or {}, os.environ)  # a cold model missed the 30 s silence limit (run 7)
    except ValueError as exc:
        parser.exit(2, f"error: {exc}\n")

    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = ROOT / "evals" / "results" / run_id
    run_dir.mkdir(parents=True)
    results: dict[str, list[ScenarioResult]] = {}

    for si, name in enumerate(names):
        results[name] = []
        scored, runs, retries = 0, 0, args.quota_retries
        while scored < args.attempts:
            runs += 1  # each run gets its own attempt-N folder, so a quota-hit run's evidence is kept
            print(f"[{name}] attempt {runs} ({scored + 1} of {args.attempts} scored)", flush=True)
            r = run_attempt(name, runs, expectations[name], run_dir, args.audio, args.simulator, args.judge, stack=args.stack)
            results[name].append(r)
            print(f"  -> {r.status} judge={r.judge_passed} violations={r.violations} notes={r.notes}", flush=True)
            (run_dir / "summary.md").write_text(render_summary(run_id, results, args.attempts), encoding="utf-8")
            if r.status == "pass":
                break
            if retry_for_quota(r, retries):
                retries -= 1
                print(f"  the bot's LLM hit its rate limit: running this attempt again in {args.quota_pause:.0f} s (not scored)", flush=True)
                time.sleep(args.quota_pause)
                continue
            scored += 1
            if scored < args.attempts:
                time.sleep(args.sleep)
        print(f"[{name}] {scenario_outcome(results[name], args.attempts)[1]}", flush=True)
        if any(DAILY_QUOTA_NOTE in r.notes for r in results[name]):
            print(f"stopping: {DAILY_QUOTA_NOTE} (the remaining scenarios would fail at once)", flush=True)
            break
        if si < len(names) - 1:
            time.sleep(args.sleep)

    print(f"summary: {run_dir / 'summary.md'}")
    return 0 if all(scenario_outcome(rs, args.attempts)[0] == "pass" for rs in results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
