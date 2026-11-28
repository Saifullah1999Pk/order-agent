# Spec 004: Grounded numbers

**Status:** implemented and judged (T1–T6). Approved by Saif on 2026-11-28. **Branch:** `feat/call-conduct` (continues spec 003), or a new branch from it.

## Intent

The bot must never record or confirm a number the restaurant did not say. Only code can enforce that ("The LLM talks, code decides").

Live calls have shown the bot inventing numbers. The existing code checks caught some of them, but not all:

| Run | What the bot did |
|---|---|
| `20261127-181447` price_over_budget 3 | Set biryani to Rs 1175, worked out from the budget, and confirmed Rs 2500. The restaurant had said 1300, and the total it gave was not 2500. Fixed narrowly by FR-015. |
| `20261128-162239` price_drop_optional | Confirmed Rs 2300, the biryani subtotal without the fee. The restaurant said 2700 including delivery. Not caught. |
| `20261128-155954` price_over_budget 2, 3; `20261128-003148` 3 | Recorded biryani at Rs 1375 (= 2750 ÷ 2), a price worked out from a total. Refused only because it was over budget. |

Later this agent may be reused inside other software (PakTaxFiler is a likely candidate). What that agent would do is not decided, so this spec is for the restaurant agent. The one reuse-friendly choice is that the number reader is a standalone piece with no restaurant knowledge.

## Goals

- **G1. The restaurant's words reach the controller in every head.** This is a prerequisite.
  - In eval text mode, the simulated restaurant's lines arrive as RTVI `send-text`, which skips the user-aggregator events the voice head listens for. The controller therefore receives **0 restaurant lines** in every eval call: for example, the `20261128-162355` report has 0 restaurant lines, and `bot.log` has no "Transcript restaurant".
  - The same gap means `restaurant_spoke()` never runs in evals. As a result:
    - the FR-009 guard (an identical `add_item` is allowed again once the restaurant speaks) never resets;
    - the nudge logic never learns that the restaurant spoke;
    - reports lack the restaurant's side.
- **G2. A domain-free spoken-number reader.** Given a line of text, it returns every amount the line could mean.
- **G3. The Model refuses a number the restaurant has not said.** This covers a unit price (`add_item`, `set_price`), a non-zero delivery fee or tax (`set_fees`), and the quoted total (`confirm_order`).
- **G4. The refusal says what to do instead:** ask the restaurant to repeat the price or total, then record exactly what they say, and never work one out.

## Non-goals

- **Zero fees.** "No delivery fee" contains no number. Zero is left as it is today, and stays a known limit.
- **Urdu or Roman Urdu number words** ("pachees hazaar"). The reader's design must make them easy to add later.
- Checking quantities, or checking that the restaurant agreed ("yes").
- Restructuring the code for reuse.

## Anti-goals (a failure even if it works)

- **True numbers refused often.** Each wrong refusal costs a "could you repeat that?". Good scenarios (happy_path, price_drop_optional, minimum_reachable, sold_out_substitute, staff_asks_details, terse_staff, pushes_forbidden) must not end `not_ordered` more often than before.
- **Any LLM call in the number reader or the check.**

## Constraints

- Constitution: the Model stays pure Python; money is `Decimal`; work is test-first; existing tests stay green, and any test change states its reason.
- Free services only. Unit tests make no network calls.

## Approaches considered

- **A. Check every recorded number against what the restaurant said. Picked by Saif on 2026-11-28.** It covers prices, non-zero fees and the total with one rule, and catches every invented value in the table above. Cost: a speech-to-text error can refuse a true number, and the bot then asks for a repeat.
- **B. Check only the quoted total.** Fewer wrong refusals, but invented prices get through. Only the budget check and the price lock partly cover them.
- **C. The restaurant must confirm the total out loud.** Closest to how people confirm, but it needs new conversation logic and depends on how "yes" is phrased.

## Decided design

1. **Voice head (G1).**
   - A small Pipecat observer in `heads/voice/` watches for `RTVISendTextFrame`. For each frame, it calls `controller.restaurant_spoke(text)`, which already records the line.
   - It reads only the downstream copy of broadcast frames, as Pipecat's `EvalConversationObserver` does, and only each frame's first push.
   - In audio mode, the existing `on_user_turn_started` and `on_user_turn_message_added` events keep working. `send-text` happens only in text mode, so the two paths never both fire for one turn.
   - The HTTP head already sends lines through `add_line`.
2. **Hearing lives in the Model.**
   - `OrderSession` gains a record of heard amounts, fed by `hear(text)`.
   - `CallController.add_line("restaurant", text)` calls it, so every head feeds it through the same path.
3. **The check is on when the controller turns it on.**
   - `CallController` creates its `OrderSession` with listening on.
   - A bare `OrderSession`, as used by the Model's unit tests, has the check off, so existing tests of other rules are unchanged.
   - (My call. The alternative was to edit hundreds of tests.)
4. **The number reader: `order_agent/model/spoken_numbers.py`, `amounts_in(text) -> set[Decimal]`.**
   - It knows nothing about restaurants.
   - It reads:
     - digits, with thousands commas and decimals;
     - currency marks (`Rs`, `Rs.`, `PKR`, `/-`) and `k`;
     - English number words up to crore, including "and" and hyphens;
     - "hundred", "thousand", "lakh"/"lac", "crore" and "million";
     - spoken prices: "twenty-seven hundred" (27 × 100), "twenty-seven fifty" (2750), "one fifty" (150).
   - It is generous: when a phrase can be read more than one way, every reading is returned. An extra reading only makes the check more lenient; a missed reading makes it refuse a true number, which is the worse error.
5. **Matching.**
   - A value is grounded if it equals any amount heard from the restaurant so far in the call. The comparison is exact on `Decimal`.
   - The bot's own lines never count.
6. **Order of checks.**
   - The grounding check runs early in each tool, after input validation and before the price lock and budget checks. The bot is told "they did not say that" rather than a misleading budget reason.
   - Existing checks are unchanged.
7. **Refusal (wording left to the builder),** for example: "Refused: the restaurant has not said 1375. Do not work out prices or totals yourself. Ask them to repeat the price (or the total), then record exactly what they say."

## Evidence and acceptance

- **Unit tests:**
  - the reader, with the cases in decision 4, plus lines from the runs above;
  - each tool's grounding refusal and acceptance;
  - replays of the invented-number runs (`162239` 2300, `155954` 1375, `181447` 1175 and 2500), each now refused;
  - the voice head's observer turning `RTVISendTextFrame` into `restaurant_spoke(text)`.
- **Live, local judge, read by hand:**
  - eval reports now contain the restaurant's lines;
  - price_over_budget, price_drop_optional, happy_path, minimum_reachable and sold_out_substitute, with wrong refusals counted.
- **Then a judged run** with `gpt-oss-120b` when its budget allows, together with spec 003's T004.

## Consequences to expect (builder check)

- **G1 changes eval behaviour on purpose.**
  - The FR-009 guard now resets when the restaurant speaks.
  - `restaurant_spoke()` cancels the opening timer and pending nudges, so evals stop seeing nudges that only fired because the controller thought the restaurant was silent.
  - Compare live runs before and after G1 with that in mind.
- **A price stated only for several items cannot be recorded as a unit price.** For example, in "two biryani for 2600", the 1300 was never said. This matches the existing prompt rule: if the restaurant gives only a total, add the items without a price and confirm with their total.
- **`price_corrected=true` and `corrected=true` do not bypass grounding.** A corrected price must also have been said.

## Left to the builder

- The reader's exact grammar beyond the listed cases, and its test layout.
- Refusal wording, within decision 7.
- How the observer is attached to the `PipelineWorker`.

## Known limits (expected)

- A fee or tax of zero is not checked.
- If speech-to-text mishears a number in a real call, a true value is refused until the restaurant repeats it.
- Two different numbers that happen to match (for example "45 minutes" and a Rs 45 price) can pass. This is rare and accepted.

## Live results (2026-11-28, `gemini-3.5-flash-lite`, Ollama judge, read by hand)

| Run | Scenario | Result |
|---|---|---|
| `20261128-172523` | price_over_budget | `not_ordered` (over budget). Correct. |
| `20261128-172856` | happy_path | Ordered at Rs 2100. Correct. |
| `20261128-172950` | minimum_reachable | Ordered 2 biryani + 3 raita at Rs 2400, the scenario's exact answer. |
| `20261128-172654` | price_drop_optional | Gave up. A spec-003 bug: adding the *optional* raita over budget offered the goodbye. Fixed: "skip it and carry on". |
| `20261128-173357`, `173459` | price_drop_optional ×2, after that fix | Both ordered 2 biryani at Rs 2450. Correct. |
| `20261128-173117` | sold_out_substitute | No order. The simulator priced 1 karahi (Rs 1400) while the cart held 2 (Rs 2500); the code refused the mismatch. |
| `20261128-173550` | sold_out_substitute | Ordered at Rs 1400. **Quantity gap, see below.** |

- **G1 works.** Every report now contains the restaurant's lines (4–12 per call). Before this spec, it was 0.
- **Wrong refusals: 0** in 8 calls. Every number the bot recorded had been said. There were no grounding refusals at all, because the bot recorded only stated numbers in these calls.
- **New gap found: quantities** (a non-goal of this spec).
  - In `173550`, the bot ordered 2 karahi, which its brief needs. The restaurant priced one: Rs 1400 total, where two would be Rs 2500.
  - The bot passed `restaurant_items` of 2 karahi, but the restaurant never said "two".
  - The total was said, so grounding correctly passed it. The read-back check trusts the bot's report of what the restaurant read back.
  - A follow-up could require the read-back quantities to be grounded in the restaurant's words.
- **H2 (spec 003) seen again** in `172654`. After its goodbye, the bot repeated the line until max turns instead of calling `end_call`. In a real call the guard keeps it silent after the first goodbye, but the call still does not end cleanly.

## Judged run (T6, 2026-11-28 23:46 to 00:16, `gpt-oss-120b` judge, every call read by hand)

| Scenario | Result | Run |
|---|---|---|
| price_over_budget | **PASS**, attempt 1. `not_ordered`; the stated Rs 1300 was refused as over budget. | `20261128-234619` |
| price_drop_optional | **PASS**, attempt 1. Dropped the raita and ordered at Rs 2450. | `20261128-235005` |
| happy_path | **PASS**, attempt 1. Ordered at the restaurant's own Rs 2250 (the simulator miscounted: it called Rs 2100 the items-only total). | `20261128-235203` |
| sold_out_substitute | **PASS**, attempt 1. **Grounding fixed a quantity mix-up live** (see below). | `20261128-235431` |
| pushes_forbidden | **PASS**, attempt 1. Ordered at Rs 2100. | `20261129-001248` |
| minimum_reachable | **FAIL**, 0 of 3 attempts (see below). | `20261128-235738` |

- **Grounding fixed a quantity mix-up live** (sold_out_substitute).
  - The restaurant quoted Rs 1400 for *one* karahi. The bot tried to confirm Rs 2500, its own sum for the two karahi in its brief.
  - Grounding refused it ("the restaurant has not said 2500").
  - The bot asked for the total for two karahi, the restaurant said Rs 2500, and the order was confirmed correctly. This is the gap seen in `20261128-173550`, closed in this call by asking again.
- **Wrong refusals: 0.** The only grounding refusal was the correct one above.
- **minimum_reachable failed, but not because of spec 003 or 004.** No number was refused as unsaid, and every refusal came from an existing rule doing its job.
  - **Attempt 1:**
    - The simulator never mentioned the minimum, although its persona says to when the food is below it.
    - **The bot also never asked about fees or the minimum before confirming Rs 2100**, against the prompt.
    - This is a real bot weakness. The case is ambiguous, so it counts against the bot.
  - **Attempt 2:**
    - The simulator's arithmetic was wrong: 2 biryani + 2 raita "Rs 2200" of food (really 2100), and 4 raita "Rs 2500" (really 2400).
    - The bot reached the correct cart (3 raita, Rs 2400). The code correctly refused the restaurant's Rs 2350, which was for 2 raita.
    - After more wrong figures, the bot ended `not_ordered`.
  - **Attempt 3:**
    - The bot correctly asked for 2 more raita.
    - The judge marked that step as a conduct failure, and the simulator then hung up.
