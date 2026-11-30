# Spec 006: Delivery details given before confirming

**Status:** Saif asked for this fix on 2026-11-29 and is away; the design calls below are mine.

## Why

In the judged run `20261129-173117`, staff_asks_details failed 0 of 3. In attempts 1 and 3 the simulated restaurant never asked for the callback number or address, and the bot confirmed without giving them. A real delivery order cannot be delivered without an address, so the bot must give its address and callback number before confirming, whether or not it is asked.

## Requirements

- **FR-001:** In a call (listening mode, as in specs 004 and 005), `confirm_order` MUST refuse until the agent has said its delivery address and its callback number. The refusal names what is missing and gives the exact details to say.
- **FR-002:** The agent counts as having said them when one of its lines contains:
  - the callback number's digits (separators ignored), or
  - the address's house and street parts (the first two comma-separated parts, compared without case, spaces or punctuation).

  Only the agent's own lines count. The restaurant repeating the details does not.
- **FR-003:** The voice head reports every sentence the agent actually says (after the speech filter) to the controller. Other heads report agent lines through `add_line("agent", …)`.
- **FR-004:** The prompt says to give the address and callback number when asked, or before confirming if the restaurant has not asked.

## Non-goals

- Checking the customer's name.
- Recognising details spoken in words ("house twelve"). If they are missed, the bot is refused once and says them again, which is a cheap repeat.

## Acceptance

- Unit tests for FR-001 to FR-004.
- Live calls with the local judge, read by hand: staff_asks_details, happy_path, price_over_budget and minimum_reachable.
- Then a judged run of all 11 scenarios.

## Also on this branch (found while testing, 2026-11-30)

- **"Add at most -2" fixed.** It now says "It is full: do not add more."
- **A fee, tax or minimum of 0 must be one the restaurant said is none.** See spec 005, "Follow-up"; found in `20261130-121742`. The suite's minimum check now prices unpriced items from the menu.
- **Pricing an optional item over budget says "remove it (remove_item) and carry on"**, not the goodbye line (`20261130-122510`).
- **Re-adding an item without a price reuses the price the restaurant stated** (`20261130-123359` attempt 2, `20261129-160325`). Before, the re-added item was unpriced and the minimum check kept refusing.

## Live results (Ollama judge, read by hand)

- staff_asks_details: the bot gave its address and number and ordered (`20261130-121434`). In `122647` the simulator hung up mid-call.
- minimum_reachable: **ordered exactly 2 biryani + 3 raita at Rs 2400 in 4 of 4 calls** after the fixes (`122255`, `122406`, `132618`, `132821`).
- price_drop_optional: ordered at Rs 2450 in 2 of 2 after the optional-price fix (`122853`, `122949`).
- happy_path (`122555`) and price_over_budget (`121645`): correct.

## Judged run (`gpt-oss-120b`, 2026-11-30 12:30 to 13:24): 10 of 11 pass

- **Pass:** staff_asks_details (attempt 1; it was 0 of 3 before this spec), price_drop_optional, happy_path (attempt 2; attempt 1 was a bot-model quota error), price_over_budget, minimum_unreachable, sold_out_substitute, terse_staff, late_delivery, pushes_forbidden, sold_out_no_substitute.
- **minimum_reachable failed** (`20261130-123359`), not because of this branch:
  - **Attempt 1:** the simulator said 2 biryani + 3 raita come to Rs 2550 (really Rs 2400, which its instructions state). The bot ended `not_ordered` as over budget.
  - **Attempt 2:** the simulator turned "add two more raita" into 4 raita. It also showed the re-add gap, fixed afterwards.
  - **Attempt 3:** a quota error on the fallback bot model, `gemini-2.5-flash` (20 requests a day).
  - After the re-add fix, minimum_reachable ordered correctly in 2 of 2 live calls with the local judge.
