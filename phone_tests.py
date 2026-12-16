"""The automated phone tests (spec 012 T013): real calls through LiveKit to the robot phone, checked by code.

    uv run python phone_tests.py voices                             # once: the robot's lines, spoken by Kokoro
    uv run python phone_tests.py phones --robot 203.0.113.5:5070    # writes phones.robot.yaml, one phone per case
    uv run python phone_tests.py run [--only busy,voicemail] [--repeat 3] [--robot-log robot.jsonl]
    uv run python phone_tests.py incoming --robot-log caller.jsonl --sound heard

A run needs the robot phone (order_agent.evaltools.robot_phone) on a public address, and the test web app and test agent
on this machine, all three started with the same settings:

    ORDER_AGENT_LIVEKIT_NAME=order-agent-test  ORDER_AGENT_PHONES=phones.robot.yaml

so test calls reach only the test agent (FR-014). It uses LiveKit phone minutes and, for calls that are answered, free
Gemini requests; it stops at --max-minutes. With --robot-log it also compares our records with what the robot saw; start
the robot with a new log for each run. --fetch-log runs a command first that brings the log here.

``incoming`` makes no call: the robot caller (order_agent.evaltools.robot_phone.caller) has phoned the help line, and its
log and sound are compared with the records and reports of the test web app and agent on this machine."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from order_agent.config import Settings, load_settings
from order_agent.evaltools.phone_checks import (
    UNREACHABLE,
    check_call,
    check_incoming,
    compare_with_robot,
    expectations,
    incoming_records,
    plan,
    sip_minutes,
)
from order_agent.evaltools.robot_phone.scripts import CASES, NEED_STAFF, all_lines, voice_file

ROOT = Path(__file__).parent.resolve()
ROBOT_VOICE = "am_michael"  # not the agent's
RESTAURANT = "bundu_khan"  # the sample restaurant the robot's scripts belong to
CALL_LIMIT_SECS = 15 * 60
BETWEEN_CALLS_SECS = 3.0

Request = Callable[..., tuple[int, Any]]  # (method, path, body=None) -> HTTP status, JSON


def web_request(base: str) -> Request:
    def request(method: str, path: str, body: dict | None = None) -> tuple[int, Any]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        call = urllib.request.Request(base + path, data, {"Content-Type": "application/json"}, method=method)
        try:
            with urllib.request.urlopen(call, timeout=30) as answer:
                return answer.status, json.load(answer)
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"{}")

    return request


def make_voices(folder: Path, kokoro: Any = None) -> int:
    """A WAV for every line of the robot that has none yet; how many were made."""
    from order_agent.evaltools.robot_phone.audio import write_wav

    folder.mkdir(parents=True, exist_ok=True)
    missing = [line for line in all_lines() if not voice_file(folder, line).is_file()]
    if missing and kokoro is None:
        from order_agent.heads.livekit.local_tts import load_kokoro

        kokoro = load_kokoro()
    for line in missing:
        samples, rate = kokoro.create(line, voice=ROBOT_VOICE)
        write_wav(voice_file(folder, line), samples.clip(-1, 1) * 32767, rate)
    return len(missing)


def phones_file(robot: str, user: str, staff: str) -> str:
    """phones.yaml for the tests: one saved phone per case, one at a port where nothing listens, and a staff phone that
    plays the case ``staff`` ("none": there is none)."""
    host, _, port = robot.partition(":")
    port = int(port or 5060)
    lines = ["# Made by phone_tests.py phones: the robot phone, one entry per case", "phones:"]
    for case in expectations(attempts=1):
        there = port + 1 if case == UNREACHABLE else port
        lines.append(f'  - {{id: robot-{case}, name: "Robot: {case}", to: "sip:{user}-{case}@{host}:{there}", '
                     "purpose: restaurant}")
    if staff != "none":
        lines.append(f'  - {{id: robot-staff, name: "Robot: staff", to: "sip:{user}-{staff}@{host}:{port}", purpose: staff}}')
    return "\n".join(lines) + "\n"


def _json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class Run:
    def __init__(self, settings: Settings, request: Request, sleep: Callable[[float], None]) -> None:
        self.settings, self.request, self.sleep = settings, request, sleep
        self.expected = expectations(attempts=settings.phone_attempts)
        self.calls: list[tuple[str, dict]] = []  # (case, record)
        self.fields: dict = {}
        self.job_id = ""

    def check_app(self, cases: list[str]) -> None:
        """The app must offer the robot's phones: only a test app does."""
        status, jobs = self.request("GET", "/api/livekit/jobs")
        job = next((j for j in jobs if j.get("phones")), None) if status == 200 else None
        offered = {p["id"] for p in job["phones"]} if job else set()
        if missing := sorted({f"robot-{case}" for case in cases} - offered):
            raise SystemExit(f"The web app does not offer {', '.join(missing)}: start it with "
                             "ORDER_AGENT_PHONES=phones.robot.yaml (made by: phone_tests.py phones)")
        self.job_id = job["job_id"]
        self.fields = {**job["defaults"][RESTAURANT], "deliver_by": "23:59"}

    def one(self, case: str) -> list[str]:
        """Makes one call and waits for its end; what was wrong with it."""
        status, data = self.request("POST", "/api/livekit/phone-call", {
            "job_id": self.job_id, "choice_id": RESTAURANT, "fields": self.fields, "phone_id": f"robot-{case}"})
        if status != 200:
            return [f"the call did not start ({status}): {data.get('message', '')}"]
        call_id = data["call_id"]
        waited = 0.0
        while True:
            status, view = self.request("GET", f"/api/livekit/phone-call/{call_id}")
            if status == 200 and view["step"] == "finished":
                break
            if waited >= CALL_LIMIT_SECS:
                self.request("DELETE", f"/api/livekit/phone-call/{call_id}")
                return ["the call did not end in time; it was stopped"]
            self.sleep(1.0)
            waited += 1.0
        self.sleep(BETWEEN_CALLS_SECS)  # the report's name may follow, and the robot has hung up for sure
        found = list((self.settings.reports_dir / "phone").glob(f"*-{call_id}.json"))
        if len(found) != 1:
            return [f"there are {len(found)} records of the call, must be 1"]
        record = _json(found[0])
        if record is None:
            return ["the record cannot be read"]
        self.calls.append((case, record))
        report = _json(self.settings.reports_dir / record["report"]) if record["report"] else None
        return check_call(self.expected[case], record, report)


def listener(settings: Settings) -> Callable[[Path], str]:
    """What is said in a sound file, by the agent's own local recogniser."""
    import numpy as np

    from order_agent.evaltools.robot_phone.audio import read_wav
    from order_agent.heads.livekit.local_stt import load_whisper_model

    model = load_whisper_model(settings.whisper_model)

    def listen(path: Path) -> str:
        samples = read_wav(path) / 32768
        at_16k = np.interp(np.arange(2 * len(samples)) / 2, np.arange(len(samples)), samples).astype(np.float32)
        segments, _ = model.transcribe(at_16k, language="en", vad_filter=True)  # a call is full of pauses
        return " ".join(segment.text.strip() for segment in segments)

    return listen


def _log_lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _robot_log(args: argparse.Namespace) -> list[dict]:
    if args.fetch_log:
        subprocess.run(args.fetch_log, shell=True, check=True)  # the tester's own command
    return _log_lines(args.robot_log)


def incoming(args: argparse.Namespace, settings: Settings, sleep: Callable[[float], None]) -> int:
    from order_agent.evaltools.robot_phone.audio import first_word_secs, read_wav

    log = _robot_log(args)
    if not log:
        raise SystemExit("The robot caller's log is empty")
    if args.staff_log is None and any(entry["case"] in NEED_STAFF for entry in log):
        raise SystemExit("Callers asked for a person: give the staff phone's log too (--staff-log, --staff-sound)")
    staff_log = _log_lines(args.staff_log) if args.staff_log else []
    sleep(BETWEEN_CALLS_SECS)  # the last call's record is closed a moment after the robot has gone
    saved = [r for path in (settings.reports_dir / "phone").glob("*.json") if (r := _json(path)) is not None]
    records = incoming_records(log, saved)
    if args.sound:
        wanted = [args.sound / e["sound"] for e in log if e["sound"]]
        if args.staff_sound:
            wanted += [args.staff_sound / e["sound"] for e in staff_log if e["sound"]]
        if lost := [str(path) for path in wanted if not path.is_file()]:
            print(f"FAIL: missing: {', '.join(lost)}")
            return 1
        listen = listener(settings)
    else:
        print("The answers are not checked by ear: no --sound")
    results = check_incoming(log, records, lambda name: _json(settings.reports_dir / name),
                             (lambda name: listen(args.sound / name)) if args.sound else None,
                             (lambda name: first_word_secs(read_wav(args.sound / name))) if args.sound else None,
                             staff_log,
                             (lambda name: listen(args.staff_sound / name)) if args.sound and args.staff_sound else None)
    for case, problems in results:
        print(f"{case}: {'pass' if not problems else 'FAIL: ' + '; '.join(problems)}")
    passed = sum(not problems for _, problems in results)
    print(f"{passed} of {len(results)} calls went as they must")
    print(f"at most {sip_minutes(records):.1f} phone minutes used")
    return 0 if passed == len(results) else 1


def run(args: argparse.Namespace, settings: Settings, request: Request | None, sleep: Callable[[float], None]) -> int:
    if settings.livekit_name == Settings.model_fields["livekit_name"].default:
        raise SystemExit("Set ORDER_AGENT_LIVEKIT_NAME (for example order-agent-test) for this command, the test web app "
                         "and the test agent: calls under the default name could reach the live agent")
    if urlsplit(args.web).hostname not in ("127.0.0.1", "localhost"):
        raise SystemExit("The web app must run on this machine: its records are read from disk")
    try:
        cases = plan([c.strip() for c in args.only.split(",") if c.strip()], args.repeat)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    tests = Run(settings, request or web_request(args.web.rstrip("/")), sleep)
    tests.check_app(cases)
    passed, stopped = 0, False
    for number, case in enumerate(cases, 1):
        if sip_minutes([record for _, record in tests.calls]) >= args.max_minutes:
            print(f"stopped: {args.max_minutes:g} phone minutes are used")
            stopped = True
            break
        problems = tests.one(case)
        passed += not problems
        print(f"[{number}/{len(cases)}] {case}: {'pass' if not problems else 'FAIL: ' + '; '.join(problems)}", flush=True)
    print(f"{passed} of {len(cases)} calls went as they must")
    print(f"at most {sip_minutes([record for _, record in tests.calls]):.1f} phone minutes used")
    agree = True
    if args.robot_log:
        differences = compare_with_robot(tests.calls, _robot_log(args))
        agree = not differences
        print("our records and the robot's log agree" if agree else "\n".join(["our records differ from the robot's log:",
                                                                              *differences]))
    return 0 if passed == len(cases) and agree and not stopped else 1


def main(argv: list[str] | None = None, *, settings: Settings | None = None, request: Request | None = None,
         sleep: Callable[[float], None] = time.sleep) -> int:
    parser = argparse.ArgumentParser(description="Phone tests against the robot phone")
    commands = parser.add_subparsers(dest="command", required=True)
    voices = commands.add_parser("voices", help="make the robot's lines with Kokoro")
    voices.add_argument("--out", type=Path, default=ROOT / "voices")
    phones = commands.add_parser("phones", help="write the saved phones the tests call")
    phones.add_argument("--robot", required=True, help="the robot's address, host[:port]")
    phones.add_argument("--user", default="robot", help="the robot's --user")
    phones.add_argument("--staff", default="staff", choices=[*(c for c in CASES if c.startswith("staff")), "none"],
                        help="what the staff phone does that callers are handed over to; the agent reads it on each call")
    phones.add_argument("--out", type=Path, default=ROOT / "phones.robot.yaml")
    runs = commands.add_parser("run", help="make the calls and check them")
    runs.add_argument("--web", default="http://127.0.0.1:7860", help="the test web app on this machine")
    runs.add_argument("--only", default="", help="cases, separated by commas (default: the whole set)")
    runs.add_argument("--repeat", type=int, default=3, help="how often each failed-call case, or each --only case, is called")
    runs.add_argument("--max-minutes", type=float, default=60.0, help="no new call once this many phone minutes are used")
    runs.add_argument("--robot-log", type=Path, help="the robot's log of exactly this run")
    runs.add_argument("--fetch-log", help="a command that brings the robot's log to --robot-log after the calls")
    calls_in = commands.add_parser("incoming", help="check the calls the robot caller has made to the help line")
    calls_in.add_argument("--robot-log", type=Path, required=True, help="the robot caller's log of exactly this run")
    calls_in.add_argument("--sound", type=Path, help="the folder with what it heard, to check the answers by ear (Whisper)")
    calls_in.add_argument("--staff-log", type=Path, help="the log of the robot that plays the staff phone")
    calls_in.add_argument("--staff-sound", type=Path, help="its --keep-sound folder")
    calls_in.add_argument("--fetch-log", help="a command that first brings all of it here")
    args = parser.parse_args(argv)
    if args.command == "voices":
        print(f"{make_voices(args.out)} voice(s) made in {args.out}")
        return 0
    if args.command == "phones":
        args.out.write_text(phones_file(args.robot, args.user, args.staff), encoding="utf-8")
        print(f"Wrote {args.out}")
        return 0
    if args.command == "incoming":
        return incoming(args, settings or load_settings(), sleep)
    return run(args, settings or load_settings(), request, sleep)


if __name__ == "__main__":
    sys.exit(main())
