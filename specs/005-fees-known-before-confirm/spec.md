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
