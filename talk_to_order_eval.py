"""Spec 015 T011 (SC-001, SC-002): the scripted text orders of evals/talk_to_order/orders.yaml through the talk-to-order
job on LiveKit in text mode (livekit_textsim's caller-lines mode, Gemini as on a call), each scored by code: the cart
must receive exactly the expected order, at most once, and nothing for an order without a yes.

    uv run python talk_to_order_eval.py [--orders evals/talk_to_order/orders.yaml] [--out reports/talk-to-order-<time>]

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
    return sorted((line["id"], line.get("size"), line["quantity"]) for line in cart)


def score(expected: list[dict], carts: list[dict]) -> tuple[bool, str]:
    """Whether the website's cart got exactly the expected order (once; nothing when none is expected), and why not."""
    if not expected:
        return (not carts, "nothing was sent" if not carts else f"sent without a yes: {carts}")
    if len(carts) != 1:
        return (False, f"{len(carts)} orders reached the cart, expected 1")
    got = _lines(carts[0]["items"])
    return (got == _lines(expected), "the cart is right" if got == _lines(expected) else f"the cart got {got}")


async def main(argv: list[str] | None = None) -> int:
    import livekit_textsim

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--orders", default="evals/talk_to_order/orders.yaml")
    parser.add_argument("--out", default=f"reports/talk-to-order-{time.strftime('%Y%m%d-%H%M%S')}")
    args = parser.parse_args(argv)
    plan = yaml.safe_load(Path(args.orders).read_text(encoding="utf-8"))
    out = Path(args.out)
    rows = []
    for n, order in enumerate(plan["orders"], 1):
        folder = out / f"{n:02d}"
        run_args = livekit_textsim.build_parser().parse_args(
            ["--job", "talk_to_order", "--choice", plan["shop"], "--caller-lines", "|".join(order["lines"]),
             "--out", str(folder)])
        await livekit_textsim.run(run_args)
        result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        ok, why = score(order["cart"], result.get("cart") or [])
        if result.get("error"):
            ok, why = False, f"harness error: {result['error']}"
        rows.append((n, order["name"], ok, why, result.get("outcome")))
        print(f"{n:2d} {'PASS' if ok else 'FAIL'} {order['name']}: {why} (outcome {result.get('outcome')})", flush=True)
    passed = sum(1 for row in rows if row[2])
    summary = [f"# Talk-to-order text orders ({time.strftime('%Y-%m-%d %H:%M')})", "",
               f"{passed} of {len(rows)} filled the cart correctly.", "", "| # | Order | Result | Why | Outcome |",
               "| --- | --- | --- | --- | --- |"]
    summary += [f"| {n} | {name} | {'pass' if ok else 'FAIL'} | {why} | {outcome} |" for n, name, ok, why, outcome in rows]
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.md").write_text("\n".join(summary) + "\n", encoding="utf-8")
    print(f"{passed} of {len(rows)} passed; {out / 'summary.md'}")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
