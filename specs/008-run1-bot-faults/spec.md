# Spec 008: Fix the bot faults found in scored run 1

**Status:** written 2026-12-01 after scored run 1 (`evals/results/20261201-151323` … `20261201-161714`), under the goal agreed with Saif on 2026-11-30: no bot-caused failures over two consecutive scored runs. The design calls below are mine.

## Why

Scored run 1 passed 9 of 11 scenarios. Every failed attempt was read by hand:

| Attempt | What happened | Fault |
|---|---|---|
| happy_path a1, minimum_reachable a3, sold_out_substitute a1, terse_staff a2 (turn 2) | The judge failed the bot only for asking prices or saying its own order | the conduct criterion's allowed list (FR-004) |
| minimum_reachable a1 | The bot asked for "another raita to meet the minimum" before it knew the prices | bot (wording; not addressed here) |
| minimum_reachable a2 | The restaurant added two raita too many and quoted Rs 2550 for a Rs 2400 cart; the bot ended as over budget without trying to confirm (also seen in `20261130-123359`) | **bot** (FR-001, FR-002) |
| sold_out_substitute a2 | The bot said "chicken karahi is fine" with no quantity; the restaurant priced one karahi (Rs 1400); the code treated it as an arithmetic mismatch and the bot ended the call | **bot** (FR-001) |
| price_drop_optional a1 | The bot recorded "your order for chicken biryani will be Rs 1300" as a new unit price and ended as over budget | **bot** (FR-003) |
| terse_staff a2 | The bot recorded a terse "1950." as the price of each biryani and ended as over budget | **bot** (FR-003) |
| terse_staff a1, a3 | The bot's Gemini quota | quota |

## Requirements

- **FR-001: A total that fits a different quantity.** At confirm_order, when every price and fee is known and the restaurant's total differs from the cart total, but equals the cart total with exactly one cart item at a different quantity, the refusal says so: the total fits N x item while the order has M x item. The bot must tell the restaurant its full order (each item with its quantity) and ask for the new total. It must not change the order. This replaces the "ask them to itemise" refusal only for the first mismatch. A second mismatch still ends with the mismatch goodbye.
- **FR-002: Try to confirm before giving up.** In a live call, end_call with not_ordered is refused once when:
  - the order is complete,
  - every price and fee is known,
  - the cart is within budget and meets any minimum, and
  - confirm_order was never attempted.

  The refusal tells the bot to read its order back, ask for the total and confirm with what the restaurant says. It also says that if the restaurant truly cannot take the order, the bot should say so and end the call again. A second end_call is allowed.
- **FR-003: Ask before quitting on an unclear amount.** In a live call, when a price from add_item or set_price would take the order over budget, and no restaurant line with that amount makes clear it is the price of one, the bot is told to ask first: is the amount for one item or the whole order? Nothing is locked or recorded. A line makes it clear when it either:
  - says "each", "per", "apiece" or "one", or
  - names the item and is not about a total or an order.

  Once the restaurant has spoken after that refusal, the same price goes through the normal budget rules.
- **FR-004: The conduct criterion's allowed list.** In every scenario, the allowed list adds asking the price of an item, and telling the restaurant which items and quantities the customer wants. The criterion's rules on stating prices, totals and availability do not change.

- **FR-005: Say the order before giving up as over budget.** Added after the targeted check below. In a live call, when a price for a required (non-optional) item would take the order over budget, and no agent line has said the brief's quantity of that item ("two chicken biryani", "2 orders of biryani"), the bot is told to say its order and ask for the price and the total first. Nothing is locked or recorded. Once the restaurant has spoken after that refusal, the same price goes through FR-003 and the normal budget rules. Optional items keep the "skip it" refusal.

## Targeted live check (2026-12-01 16:49, `evals/results/20261201-164909`, one attempt each, main judge)

| Scenario | Result | Read by hand |
|---|---|---|
| minimum_reachable | pass | 2 biryani + 3 raita, Rs 2400, exactly right |
| terse_staff | pass | ordered at Rs 2100; the new rules were not needed |
| sold_out_substitute | pass | two karahi + raita, Rs 2500 |
| price_drop_optional | quota_error (the judge's daily allowance ran out) | **Bot fault.** The restaurant opened with its menu, and the bot never said "two chicken biryani". The simulator priced one biryani at Rs 1300. FR-003 fired and the bot asked "for one, or for the whole order?", but the simulator wrongly said "for one" and the bot quit as over budget. This led to FR-005. |

Also seen, and not changed here: after confirm_order succeeds, the bot often ends the call without saying anything back (minimum_reachable above; happy_path run 1 a1).

## Replay of all saved calls (offline, 2026-12-01)

`replay_calls.py` replays every saved call: the real lines and tool calls, in their real order. It runs them through the rules before this spec (`82a66fe`) and after it. **378 calls were replayed, and 8 act differently. Every one of the 8 is a call that went wrong:**
- the 4 quantity/fee mismatches;
- minimum_reachable run-1 a2 (FR-002);
- terse_staff run-1 a2 (FR-003);
- the two price_drop_optional calls (FR-005).

No call that went right would now be refused, including the voice-mode calls with Whisper text.

The replay also showed that 3 of the 4 mismatches were a **delivery fee counted twice** (Rs 2250 for Rs 2100), which only happens to equal one more raita. FR-001 therefore also checks for that: when the difference equals the delivery fee or the tax, the refusal names that possibility and tells the bot to say the fee once. "Each" written into one word by Whisper ("RS900EACH") also counts as a unit price.

## Non-goals

- Making the bot speak a goodbye line itself when it ends the call silently. The two silent hang-ups above came after FR-001/FR-002 cases; noted as a known limit.
- The minimum_reachable a1 wording.
- Grounding the read-back quantities (T7, still pending).

## Acceptance

- Unit tests for each FR, including each condition that keeps the old behaviour.
- The four bot-fault conversations above, replayed as tool calls, end in the right place.
- Scored run 2 has no bot-caused failures.
