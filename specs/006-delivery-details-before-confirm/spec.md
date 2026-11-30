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
