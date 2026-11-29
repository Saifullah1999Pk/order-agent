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
