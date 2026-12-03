# Spec 009: Say yes and goodbye before hanging up on a confirmed order

**Status:** written 2026-12-01. It comes from mining all saved calls offline, at Saif's request to work more efficiently and fix root causes. The design calls below are mine.

## Why

Mining the 153 saved calls since 2026-11-28 (offline) showed this as the bot's most common habit. Of 80 ordered calls:
- **69 end on the restaurant's line**: the bot never said anything after confirm_order succeeded.
- In **31** of them, the restaurant had just asked "Would you like to place the order?".

The bot confirmed in code and hung up without a "yes". On a real phone call, a restaurant may not place an order it never heard accepted. The confirm result said "Thank the restaurant and call end_call", and the LLM usually went straight to end_call. The judge does not score this, so it never showed up in a score.

## Requirements

- **FR-001: An exact closing line.** When confirm_order succeeds, its result gives the exact line to say: "Yes, please go ahead with the order. Thank you, goodbye." In a voice call, code ends the call once the line is said. Through the HTTP head, the client says it (a transcript line) and then calls end_call.
- **FR-002: Code ends the call.** Once the agent has said the whole line, the controller ends the call as `ordered` and hangs up after the line is spoken. This is the same mechanism as the over-budget and mismatch goodbyes. It only applies to a confirmed order. The speech filter says the line at most once.
- **FR-003: Never a silent hang-up, never a dropped order.** In a live call, if end_call(ordered) comes before the agent has said anything since the order was confirmed, it is refused once with the exact line. A second end_call(ordered) is allowed. A bot that ignores the line still ends the call as ordered, not as call_dropped.
- **FR-004:** The prompt's closing rule says to say the line the confirm result gives.

## Non-goals

- The wording of what the restaurant says after the line (the call ends).
- Calls that end as not_ordered (they already have exact goodbye lines, or say their own reason).

## Acceptance

- Unit tests for each FR, including the once-only refusal and the not-listening case.
- `replay_calls.py` shows that only end_call(ordered) steps change.
- A live check: ordered calls end with the bot's line.

## Replay (offline, 2026-12-01)

Of the replayed calls that reach a confirmed order under today's rules, **21 of 21** ended silently. Each now gets the once-only refusal asking for the closing line. Older calls stop earlier, at confirm, because of rules added since they were made, so they never reach this step.

Still to check live: whether the bot says the line after being asked. If it calls end_call again instead, that is allowed (FR-003).

## Review fixes (2026-12-01)

- If the bot says the closing line before the order is confirmed, the speech filter no longer swallows the same line after it (the controller reports "ignored", so the line may be said and reported again).
- The confirm result and the prompt say to call end_call after the line, so the HTTP head, which has no speech filter, works too.
- Known limit: the voice head also records the whole turn's text when the turn ends. Text said before confirm_order in the same turn can therefore count as "spoke after confirming" and let a silent end_call through. This never fails a call; it only weakens FR-003 in that case.
