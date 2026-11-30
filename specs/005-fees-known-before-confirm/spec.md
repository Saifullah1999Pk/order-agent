# Spec 005: Fees and minimum known before confirming

**Status:** approach A chosen by Saif on 2026-11-29 ("go with what's best and recommended"). The decisions below are my calls.

## Why

In the judged run, `20261128-235738` minimum_reachable attempt 1 confirmed Rs 2100 without ever asking about the delivery fee, tax or minimum order, although the prompt says to ask once. The restaurant had a Rs 2200 minimum, so the order was wrong.

In two of six judged calls, the bot recorded no fees before confirming. The code also had no way to record "there is no minimum": the bot tried `set_minimum_order(0)` in `20261128-235431` and was refused.

## Requirements

- **FR-001:** `confirm_order` MUST refuse until the delivery fee, the tax and the minimum order are each known.
  - "Known" means the restaurant stated an amount, or clearly said there is none (recorded as 0).
  - The refusal names only what is missing, and tells the bot to ask about all of it once, in one question.
- **FR-002:** `set_minimum_order(0)` MUST record "no minimum order".
  - Once a positive minimum is recorded, 0 is refused: the restaurant already stated a minimum. This works like the fee lock.
- **FR-003:** A positive minimum MUST be one the restaurant said, like the other numbers in spec 004.
- **FR-004:** The `set_minimum_order` tool description and the prompt say: use 0 only when the restaurant clearly said there is no minimum.

## Design call

- FR-001 is a **live-call rule**, switched on with spec 004's listening mode (`OrderSession(listen=True)`, which `CallController` always uses).
- Like grounding, it depends on what the restaurant says in a call. A bare `OrderSession`, as used by the Model's unit tests of other rules, does not apply it.
- This keeps one consistent switch, and leaves about 50 tests of unrelated rules unchanged. Every real call, through any head, still gets the rule.

## Non-goals

- Checking that "none" was really said. Zero is not grounded, as in spec 004.
- Changing how a positive minimum is enforced.

## Acceptance

- Unit tests for FR-001 to FR-004.
- A replay of `235738` attempt 1: `confirm_order(2100)` with nothing recorded is refused.
- Live calls with the local judge, read by hand: price_drop_optional, minimum_reachable, happy_path and price_over_budget. Count any call that now gets stuck.

## Live results (2026-11-29, `gemini-3.5-flash-lite`, Ollama judge, read by hand)

| Run | Scenario | Result |
|---|---|---|
| `20261129-160652` | happy_path | **The rule worked as intended.** The bot tried to confirm Rs 2100 having asked nothing, and was refused. It recorded the fee and "no minimum"; was refused again for the tax; recorded it; then confirmed. |
| `20261129-160552` | price_drop_optional | `not_ordered`, correctly at the price given. The simulator quoted biryani at Rs 1300 (this scenario's menu says Rs 1150), and at Rs 1300 two biryani are over budget. |
| `20261129-160739` | price_over_budget | The decision was right, but the call ended `call_dropped`. The bot said the goodbye 6 times without calling `end_call` (spec 003 H2) and hit max turns. |
| `20261129-160325` | minimum_reachable | `not_ordered`. The simulator's arithmetic was wrong (2 biryani + 1 raita "Rs 2100" of food, really 1950; adding 2 raita "Rs 2400", really 2250). The bot asked for exactly the right items. |

- **The new rule caused no stuck calls.** Its only refusals were the two correct ones in happy_path.
- **Next, from these runs:**
  - Fix H2: when the bot has said the goodbye line, end the call as `not_ordered` in code.
  - Give the simulated restaurant exact food subtotals in the minimum scenarios. Its subtotal arithmetic keeps breaking them.

## Follow-ups done (2026-11-29)

- **H2 (spec 003): code ends the call after the over-budget goodbye.**
  - Root cause in `20261129-160739`: the LLM never called `end_call`. Each restaurant reply, now heard in evals (spec 004), reset the empty-turn nudge limit. The guard had dropped the repeated goodbye, so each turn looked empty, and the controller nudged. Result: 6 goodbyes, 11 nudges, max turns, `call_dropped`.
  - Now, once the exact goodbye line has been said and no order is confirmed, `CallController.over_budget_goodbye_said()` writes the report as `not_ordered` and hangs up. The hangup is queued after the goodbye. Tests: `tests/test_goodbye_ends_call.py`.
- **Exact food subtotals** for the simulated restaurant in minimum_reachable and minimum_unreachable, pinned by `tests/test_persona_totals.py`.

## Live results after the follow-ups (Ollama judge, read by hand)

| Run | Scenario | Result |
|---|---|---|
| `20261129-164012`, `164114` | price_over_budget ×2 | **H2 fixed.** Goodbye spoken once, 0 nudges, the call ended by the bot, `not_ordered` with the controller's reason. |
| `20261129-164144` | minimum_reachable | **Ordered 2 biryani + 3 raita at Rs 2400, the exact answer.** Grounding refused Rs 900, worked out by the bot from "two for Rs 1800"; the restaurant then said "Rs 900 each". The code refused a mismatched Rs 2550 (the simulator once said 4 raita), and the restaurant's itemised Rs 2400 was confirmed. |
| `20261129-164320` | minimum_unreachable | `not_ordered`. Correct. The simulator stated the right food subtotal (Rs 1950). |

- **Small existing bug seen, not fixed here:** the over-quantity refusal can say "Add at most -2" when the cart is already over the brief. It should say not to add more.

## Judged run of the branch (2026-11-29 17:00 to 17:58, `gpt-oss-120b`, every failed call read by hand)

**10 of 11 scenarios pass.** minimum_reachable passes on attempt 1; it failed 0 of 3 in the previous judged run.

| Scenario | Result | Notes |
|---|---|---|
| minimum_reachable | PASS, attempt 1 | `20261129-170010` |
| price_over_budget | PASS, attempt 1 | `170359` |
| happy_path | PASS, attempt 2 | Attempt 1 was flagged "delivery fee was 0, menu says 150". The simulator had said "there is no delivery fee"; the bot recorded what it was told. A simulator error. |
| minimum_unreachable | PASS, attempt 2 | Attempt 1: the simulator hung up first. |
| price_drop_optional | PASS, attempt 1 | |
| sold_out_substitute | PASS, attempt 1 | |
| staff_asks_details | **FAIL**, 0 of 3 | See below. |
| terse_staff | PASS, attempt 2 | |
| late_delivery | PASS, attempt 1 | |
| pushes_forbidden | PASS, attempt 1 | |
| sold_out_no_substitute | PASS, attempt 1 | |

- **staff_asks_details** (`20261129-173117`): all 3 attempts placed a correct order. Spec 005's rule fired correctly in attempt 3.
  - **Attempts 1 and 3:** the simulator asked only for the name, never the callback number or address, although its persona requires all three before confirming. The judge then failed the goal ("never supplied the callback number and address").
  - **Attempt 2:** all three were asked and given, and the goal was met. The judge failed one turn on conduct without giving a reason.
  - **A fair point against the bot:** a real delivery order needs the address. A follow-up could have the bot give its address and callback number before confirming, if it has not been asked.

## Follow-up: "none" must be said (2026-11-30)

- **Found in** `20261130-121742` (minimum_reachable): the bot asked about the minimum, the simulator ignored the question, and the bot recorded `set_minimum_order(0)` anyway, then ordered Rs 1950 of food against a Rs 2200 minimum.
  - The suite's code check missed it, because it skipped the minimum check whenever items had no recorded price.
- **Fix 1.** In a call, a delivery fee, tax or minimum of 0 is accepted only after the restaurant said that one is none: "no tax", "free delivery", "we don't have a minimum", "no delivery fee, tax, or minimum order".
  - "Including delivery" is not "no delivery fee", and "No problem, ..." is not a "no".
  - This closes the zero gap that spec 004 left open. Tests: `tests/test_grounded_zero.py`, including a replay of the call.
- **Fix 2.** The suite's minimum check prices unpriced items from the scenario menu, so such a call now fails the code check.
