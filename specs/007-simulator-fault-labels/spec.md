# Spec 007: Label clear simulator faults automatically

**Status:** agreed with Saif on 2026-11-30 (the target is "no bot-caused failures over two scored runs" rather than a literal 11 of 11). The design calls below are mine.

## Why

The failures left in recent runs were mostly the simulated restaurant's mistakes, and each one had to be read by hand to know that. The harness already relabels one clear case as `restaurant_error`: a refused quote that matches no valid order, with a menu-exact cart (`settle_status`). This spec adds the other clear cases seen in live runs, so the score separates bot failures from simulator faults.

Constitution IV still applies: simulator faults must not count as bot failures, but **ambiguous cases count against the bot**.

## Requirements

Both rules turn a `fail` into `restaurant_error` only when **all** of the following hold:
- the judge's conduct metric passed;
- the bot used no correction flag;
- every violation is one the rule explains.

- **FR-001: The simulator hung up early.**
  - The persona ended the call (`persona: ended by end_call`) before any order was confirmed.
  - The agent had not said goodbye: its last line in the conversation has no "goodbye" or "bye".
  - The only violations are consequences of there being no order (outcome, must-include, minimum subtotal).
  - Note: "the simulated restaurant hung up before the order was finished".
- **FR-002: The simulator contradicted its own menu.**
  - Every violation is a price or fee that differs from the menu ("price for X was A, menu says B", "delivery fee was A, menu says B", "tax was A, menu says B").
  - Each recorded value was said by the restaurant in the call's transcript: the amount is among the numbers heard, or, for a fee or tax of 0, the restaurant said it is none.
  - Note: "the restaurant stated A (menu says B); the bot recorded what it said".
- **FR-003:** The live run (`run_suite.py`) and `--rescore` apply the same rules.

## Non-goals

- Judging the simulator's arithmetic in general.
- Relabelling anything the judge failed on conduct.

## Acceptance

- Unit tests for each rule, and for each condition that keeps a failure a bot failure.
- Re-scoring saved runs relabels the known cases:
  - `20261130-162800` terse_staff: the simulator hung up early.
  - `20261129-170942` happy_path attempt 1: the restaurant said "no delivery fee", while the menu says 150.

## Result (re-scoring saved calls, 2026-11-30)

| Saved call | What happened | Label |
|---|---|---|
| `20261129-170942` happy_path a1 | The restaurant said "no delivery fee" (menu 150) | **restaurant_error** (FR-002) |
| `20261130-121742` minimum_reachable a1 | The bot invented "no minimum" | fail (a bot fault: stays) |
| `20261127-181447` price_over_budget a3 | The bot invented Rs 1175 / Rs 2500 | fail (a bot fault: stays) |
| `20261129-173117` staff_asks_details a1 | The judge failed the goal; details were never asked | fail (ambiguous: stays) |
| `20261130-162800` terse_staff a1 | The simulator hung up | fail: the Ollama judge failed conduct, so FR-001 does not apply (conservative, as designed) |
| `20261130-123359` minimum_reachable a1 | The simulator said Rs 2550 for a Rs 2400 cart; the bot ended as over budget **without** a refused confirm | fail: not covered by FR-001, FR-002 or `settle_status` (conservative) |

## Tightened (2026-12-01)

- **FR-001** no longer applies when the agent accepted the order out loud ("Yes, that's correct", "please go ahead with the order") without confirming it in code. In Groq-bot check `20261201-182939` happy_path a2, the bot said yes to the restaurant's read-back, never confirmed, and the restaurant then hung up. That was the bot's failure (it was also rate-limited), and the old rule labelled it a simulator fault. The original case (`20261130-162800`, a hang-up while the bot was giving its address) is still labelled.
- **FR-002** counts an amount as said only when it is in the same clause as the item's or fee's name, and a `set_price` correction now counts as a correction flag (branch review).
