"""Spec 015 T011 (SC-001, SC-002): the scripted text orders of evals/talk_to_order/orders.yaml through the talk-to-order
job on LiveKit in text mode (livekit_textsim's caller-lines mode, Gemini as on a call), each scored by code: the cart
must receive exactly the expected order, at most once, and nothing for an order without a yes.

    uv run python talk_to_order_eval.py [--orders evals/talk_to_order/orders.yaml] [--out reports/talk-to-order-<time>]
        [--pause 60]

Uses Gemini (a few requests per order). Writes each order's files into --out/<n>/ and summary.md.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path

import yaml


def _lines(cart: list[dict]) -> list[tuple]:
    return sorted((line["id"], line.get("size"), line["quantity"], tuple(sorted(line.get("toppings") or ())))
                  for line in cart)


def score(expected: list[dict], carts: list[dict]) -> tuple[bool, str]:
    """Whether the website's cart got exactly the expected order (once; nothing when none is expected), and why not."""
    if not expected:
        return (not carts, "nothing was sent" if not carts else f"sent without a yes: {carts}")
    if len(carts) != 1:
        return (False, f"{len(carts)} orders reached the cart, expected 1")
    got = _lines(carts[0]["items"])
    return (got == _lines(expected), "the cart is right" if got == _lines(expected) else f"the cart got {got}")


NOT_MEASURED = "not measured"


def measured(report: dict | None) -> bool:
    """Whether the call says anything about the agent: not when the LLM failed for good and the job said its
    unavailable line (Gemini's free quota, for example)."""
    from order_agent.jobs.talk_to_order.job import UNAVAILABLE_LINE

    lines = (report or {}).get("transcript") or []
    return not any(line.get("role") == "agent" and line.get("text") == UNAVAILABLE_LINE for line in lines)


def summarise(rows: list[tuple]) -> tuple[list[str], int, int]:
    """The summary's lines, the orders that passed and the orders measured; rows are (n, name, result, why, outcome)
    with result "pass", "FAIL" or NOT_MEASURED."""
    counted = [row for row in rows if row[2] != NOT_MEASURED]
    passed = sum(1 for row in counted if row[2] == "pass")
    head = f"{passed} of {len(counted)} measured orders filled the cart correctly"
    skipped = len(rows) - len(counted)
    head += f"; {skipped} not measured (Gemini could not answer)." if skipped else "."
    lines = [f"# Talk-to-order text orders ({time.strftime('%Y-%m-%d %H:%M')})", "", head, "",
             "| # | Order | Result | Why | Outcome |", "| --- | --- | --- | --- | --- |"]
    lines += [f"| {n} | {name} | {result} | {why} | {outcome} |" for n, name, result, why, outcome in rows]
    return lines, passed, len(counted)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--orders", default="evals/talk_to_order/orders.yaml")
    parser.add_argument("--out", default=f"reports/talk-to-order-{time.strftime('%Y%m%d-%H%M%S')}")
    parser.add_argument("--pause", type=float, default=60.0,
                        help="seconds between orders, so Gemini's free tier (15 requests a minute) keeps up")
    return parser


async def main(argv: list[str] | None = None) -> int:
    import livekit_textsim

    args = build_parser().parse_args(argv)
    plan = yaml.safe_load(Path(args.orders).read_text(encoding="utf-8"))
    out = Path(args.out)
    rows = []
    for n, order in enumerate(plan["orders"], 1):
        if n > 1 and args.pause:
            await asyncio.sleep(args.pause)
        folder = out / f"{n:02d}"
        run_args = livekit_textsim.build_parser().parse_args(
            ["--job", "talk_to_order", "--choice", plan["shop"], "--caller-lines", "|".join(order["lines"]),
             "--out", str(folder)])
        await livekit_textsim.run(run_args)
        result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        report = json.loads((folder / result["report"]).read_text(encoding="utf-8")) if result.get("report") else None
        ok, why = score(order["cart"], result.get("cart") or [])
        verdict = "pass" if ok else "FAIL"
        if result.get("error"):
            verdict, why = "FAIL", f"harness error: {result['error']}"
        elif not measured(report):
            verdict, why = NOT_MEASURED, "Gemini could not answer (the job said its unavailable line)"
        rows.append((n, order["name"], verdict, why, result.get("outcome")))
        print(f"{n:2d} {verdict} {order['name']}: {why} (outcome {result.get('outcome')})", flush=True)
    lines, passed, counted = summarise(rows)
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"{lines[2]} {out / 'summary.md'}")
    return 0 if passed == counted == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
