"""Replay saved real calls through the rules engine and show where a code change would act differently.

    uv run python replay_calls.py [--base REV] [--results evals/results]

Each saved call (report JSON + bot.log under evals/results) is rebuilt in its real order: the transcript's times
for the agent's and the restaurant's lines, and the bot log's times for each tool call (matched in order to the
report's tool events). The lines and the recorded tool calls are fed to a fresh listening OrderSession, once with
the working tree's rules and once with the rules at --base (default HEAD), and the first step where the two
disagree is printed for each call. Free and offline: use it before spending live quota on a fix.

Only the first difference per call means anything: after it, the real bot would have reacted differently.
Calls whose tool calls cannot be matched to the bot log are skipped. A refusal the controller made itself (the
same-turn guard) is replayed as a plain tool call, so it can show up as a difference on both sides.
"""

from __future__ import annotations

import argparse
import glob
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path

CALL = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+).*Calling function \[(\w+):")
ANSI = re.compile(r"\x1b\[[0-9;]*m")
TOOL_NAME = {"end_call": "end"}
ROOT = Path(__file__).resolve().parent


def _dec(value):
    return None if value is None else Decimal(str(value))


def _run_tool(s, tool: str, a: dict):
    if tool == "add_item":
        return s.add_item(a["name"], a["quantity"], _dec(a.get("unit_price_pkr")), bool(a.get("price_corrected")))
    if tool == "set_price":
        return s.set_price(a["name"], _dec(a["unit_price_pkr"]), bool(a.get("price_corrected")))
    if tool == "remove_item":
        return s.remove_item(a["name"])
    if tool == "set_fees":
        return s.set_fees(_dec(a.get("delivery_fee_pkr")), _dec(a.get("tax_pkr")), bool(a.get("corrected")))
    if tool == "set_minimum_order":
        return s.set_minimum_order(_dec(a["minimum_pkr"]))
    if tool == "confirm_order":
        items = a.get("restaurant_items")
        return s.confirm_order(_dec(a["quoted_total_pkr"]), a["delivery_minutes"], None if items is None else [(n, q) for n, q in items])
    if tool == "end":
        return s.end(a["outcome"], a["reason"])
    return None


def replay(results: Path) -> dict[str, list[dict]]:
    """Every replayable call under results -> its tool results, in order (uses whichever order_agent is imported)."""
    from order_agent.model.brief import load_brief
    from order_agent.model.rules import OrderSession

    out: dict[str, list[dict]] = {}
    for attempt in sorted(results.glob("*/*/attempt-*")):
        reports = sorted(glob.glob(str(attempt / "[0-9]*.json")))  # the report (named by its time)
        log = attempt / "bot.log"
        brief_path = ROOT / "evals" / "briefs" / f"{attempt.parent.name}.yaml"
        if not reports or not log.exists() or not brief_path.exists():
            continue
        report = json.loads(Path(reports[0]).read_text(encoding="utf-8"))
        calls = []
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
            m = CALL.match(ANSI.sub("", line))
            if m:
                calls.append((datetime.fromisoformat(m.group(1).replace(" ", "T")), TOOL_NAME.get(m.group(2), m.group(2))))
        events = report["tool_events"]
        if [t for _, t in calls] != [e["tool"] for e in events]:
            continue
        timeline = [(datetime.fromisoformat(t["at"]), 0, "line", t) for t in report["transcript"]]
        timeline += [(at, 1, "tool", e) for (at, _), e in zip(calls, events, strict=True)]
        timeline.sort(key=lambda x: (x[0], x[1]))
        s = OrderSession(load_brief(brief_path), datetime.fromisoformat(report["started_at"]), listen=True)
        steps = []
        for _, _, kind, item in timeline:
            if kind == "line":
                (s.hear if item["role"] == "restaurant" else s.agent_said)(item["text"])
                continue
            try:
                r = _run_tool(s, item["tool"], item["args"])
                ok, msg = (r.ok, r.message) if r else (None, "")
            except Exception as exc:  # noqa: BLE001 - a crash is a difference worth seeing
                ok, msg = None, f"EXCEPTION {exc!r}"
            steps.append({"tool": item["tool"], "args": item["args"], "ok": ok, "message": msg})
        out[str(attempt.relative_to(results))] = steps
    return out


def _replay_at(rev: str, results: Path) -> dict[str, list[dict]]:
    """Replay with the order_agent package as it was at a git revision (in a subprocess)."""
    with tempfile.TemporaryDirectory() as tmp:
        archive = subprocess.run(["git", "archive", rev, "order_agent"], check=True, capture_output=True, cwd=ROOT).stdout
        tarfile.open(fileobj=BytesIO(archive)).extractall(tmp, filter="data")
        code = (
            "import json, sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path; import replay_calls as r; "
            "print(json.dumps(r.replay(Path(sys.argv[2]))))"
        )
        done = subprocess.run([sys.executable, "-c", code, tmp, str(results)], check=True, capture_output=True, text=True,
                              encoding="utf-8", cwd=ROOT)
        return json.loads(done.stdout)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", default="HEAD", help="git revision to compare the working tree's rules with (default HEAD)")
    parser.add_argument("--results", default="evals/results", help="folder of saved runs")
    args = parser.parse_args()
    results = Path(args.results).resolve()
    base, now = _replay_at(args.base, results), replay(results)
    missing = sorted(set(base) ^ set(now))
    for call in missing:
        print(f"{call}: replayed on one side only ({'now' if call in now else args.base})")
    differ = 0
    for call in sorted(now):
        for a, b in zip(base.get(call, []), now[call], strict=False):  # only the shared steps
            if a["ok"] != b["ok"] or a["message"] != b["message"]:
                differ += 1
                print(f"{call}: {b['tool']} {json.dumps(b['args'])[:100]}")
                print(f"    {args.base}: ok={a['ok']} {a['message'][:160]}")
                print(f"    now:  ok={b['ok']} {b['message'][:160]}")
                break
    print(f"{len(now)} calls replayed; {differ} act differently from {args.base}; {len(missing)} on one side only.")


if __name__ == "__main__":
    main()
