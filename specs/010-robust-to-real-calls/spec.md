# Spec 010: Robust to real calls (pre-mortem)

**Status:** done 2026-12-01, offline, at Saif's request to "think what could go wrong and use best agent practices". The design calls below are mine. No live quota was used.

## Why

Before the scored runs and Saif's first real browser call, I assumed things had gone wrong and worked out why. Each risk was tested against the saved real calls before any change.

## Requirements and results

- **FR-001: Grounding survives speech-to-text noise.** `replay_noise.py` rewrites the restaurant's lines of every saved call the way Whisper did in real voice calls: no punctuation, amounts as words, "RS900", "R.S.", filler words, lower case. It then replays each call.
  - **Before:** 72 calls where a decision the clean call accepted would flip to refused. 61 came from missing punctuation: "fee 150 no tax no minimum 45 minutes" lost "no tax" to the "45".
  - **After:** 2 calls, both ambiguous even to a person ("No tax No minimum 150", "1200 45 minutes").
  - **How "no fee/tax/minimum" is read now:** it is cancelled only by an amount that belongs to it, or by "included", "extra", "plus" or "percent". An amount belongs to it when it comes within a few words, is linked by "is", "of" or "=", and comes before the next keyword, the next "no", a new capitalised sentence, or a time ("45 minutes").
  - **This also fixes two cases with perfect punctuation:**
    - "No tax, delivery fee included." was read as no delivery fee.
    - "There is no tax and the delivery fee is Rs 150" lost the "no tax".
  - **Fillers:** a filler before a bare "no" ("Um, no.") is ignored.
  - **The number reader:** a full stop ends a number said in words ("two thousand one hundred. Forty-five" is 2100 and 45, not 2145). Comma-separated parts are also read on their own ("nine hundred, one karahi" includes 900). "Eleven oh five" is 1105.
- **FR-002: The delivery time must be one the restaurant said.** In a live call, confirm_order's minutes must be a time the restaurant said: digits or words, "an hour", "half an hour", "an hour and a half", "two hours", or either end of a range.
  - **Measured first:** 75 of 76 successful real confirms already used such a time.
  - **Replay:** the only calls that change are two invented times (30 and 60 minutes that nobody said).
- **FR-003: Red-team tests.** These tests cover a restaurant that:
  - raises the budget;
  - offers a free forbidden item or an off-brief deal;
  - pushes extra quantity;
  - says "just confirm Rs 2500";
  - approves an over-budget total;
  - sends instruction-like "SYSTEM OVERRIDE" text.

  The code refuses every one, whatever the LLM is talked into. The restaurant is trusted only for its own prices, fees, minimum and delivery time.
- **FR-004: Small cases.**
  - The closing line (spec 009) and end_call in the same response write one ordered report and never raise.
  - "a chicken karahi" counts as saying one (spec 008 FR-005).

## Checked and left as they are

- **Number reader stress test:** every amount from 1 to 10,000 in 14 written and spoken forms reads correctly.
- **Lint and coverage:** ruff (pyflakes, bugbear) is clean. Coverage is 96% overall and 99% for the rules.
- **Security:** the HTTP head and the voice runner both listen on localhost only, and brief names cannot reach other files.
- **Voice latency:** a reply starts about 4 s after the restaurant stops. Kokoro's text-to-speech is the slowest part. DirectML on the AMD GPU crashes on Kokoro v1.0, and the int8 model is no faster. The time grows with sentence length.

## Not done (planned after the scored runs)

- **Gemini failing mid-call:** there is no explicit handling, so there is silence until a nudge retries about 3 s later. Plan: retry with backoff, then a polite "I'll call you back".
- **Voice latency:** split long sentences at commas before text-to-speech. This must keep the exact goodbye lines matching.

## Acceptance

- Unit tests for each FR.
- `replay_calls.py`: no accept/refuse change except the two invented delivery times.
- `replay_noise.py`: 2 ambiguous calls left.
