"""Robustness check: replay saved calls with speech-to-text-like noise in the restaurant's lines.

    uv run python replay_noise.py

Each noise kind rewrites every restaurant line the way Whisper did in real voice calls (2026-11-30), then the
call is replayed through the current rules and compared with the clean replay. A step that the clean replay
accepted but the noisy one refuses is a decision that depends on how the words were transcribed: the rules
would refuse something the restaurant really said. Offline and free.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

import replay_calls as rc

ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()


def _words(n: int) -> str:
    def under_100(k):
        return ONES[k] if k < 20 else TENS[k // 10] + ("-" + ONES[k % 10] if k % 10 else "")

    parts = []
    th, rest = divmod(n, 1000)
    if th:
        parts.append(under_100(th) + " thousand")
    h, r = divmod(rest, 100)
    if h:
        parts.append(ONES[h] + " hundred")
    if r:
        parts.append(under_100(r))
    return " ".join(parts) or "zero"


def _num_to_words(m: re.Match) -> str:
    n = int(m.group(0).replace(",", ""))
    return f" {_words(n)} " if n < 100_000 else m.group(0)  # Whisper writes words with spaces around them


NOISE = {
    # Whisper wrote "RS 150", "RS900EACH", "R.S. 150"
    "RS run together": lambda t: re.sub(r"\bRs\.?\s*(\d)", r"RS\1", t),
    "R.S. with dots": lambda t: re.sub(r"\bRs\.?\s*", "R.S. ", t),
    # spoken amounts transcribed as words
    "amounts as words": lambda t: re.sub(r"\d{1,3}(?:,\d{3})+|\d+", _num_to_words, t),
    # no punctuation at all (sentence and clause boundaries lost)
    "no punctuation": lambda t: re.sub(r"[.,;!?]", "", t),
    # lower case, no commas in thousands ("2,100" -> "2100")
    "lowercase, plain digits": lambda t: re.sub(r"(\d),(\d{3})", r"\1\2", t.lower()),
    # filler words Whisper keeps
    "fillers": lambda t: "Um, " + re.sub(r"\. ", ". Uh, ", t),
}


def _replay_with(results: Path, noise) -> dict[str, list[dict]]:
    """rc.replay with every restaurant line rewritten by noise (monkeypatching the transcript as it is read)."""
    original = json.loads

    def noisy_loads(s, *a, **k):
        data = original(s, *a, **k)
        if isinstance(data, dict) and "transcript" in data:
            for line in data["transcript"]:
                if line.get("role") == "restaurant":
                    line["text"] = noise(line["text"])
        return data

    rc.json.loads = noisy_loads
    try:
        return rc.replay(results)
    finally:
        rc.json.loads = original


def main() -> None:
    results = rc.ROOT / "evals" / "results"
    clean = rc.replay(results)
    print(f"{len(clean)} calls replayed clean (since spec 004 the restaurant's lines are in the reports)")
    for name, noise in NOISE.items():
        noisy = _replay_with(results, noise)
        flips = Counter()
        examples = []
        for call, steps in clean.items():
            for a, b in zip(steps, noisy.get(call, []), strict=False):
                if a["ok"] and b["ok"] is False:
                    flips[a["tool"]] += 1
                    if len(examples) < 3:
                        examples.append(f"{call} {a['tool']} {json.dumps(a['args'])[:70]} -> {b['message'][:110]}")
                    break  # only the first difference in a call means anything
                if a["ok"] != b["ok"]:
                    break
        total = sum(flips.values())
        print(f"\n{name}: {total} call(s) where an accepted step is now refused {dict(flips) if flips else ''}")
        for e in examples:
            print("    " + e)


if __name__ == "__main__":
    main()
