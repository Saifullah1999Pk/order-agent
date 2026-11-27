# Spec 003: Call conduct

**Status**: implemented on `feat/call-conduct`; judged live check pending (T004).
**Source**: the judged `price_over_budget` run `evals/results/20261127-235449`. Scored by `gpt-oss-120b`, it failed on the judge in all 3 attempts. The code checks found 0 violations, and no attempt placed an order.

## Requirements

- **FR-001**: The bot MUST NOT ask for fewer than its brief's quantity to fit the budget.
  - The over-budget refusal names the brief's quantity and says "never ask the restaurant for fewer". The prompt says the same.
  - Evidence: attempt 3, and earlier `20261127-190950` attempt 1. Both times the bot asked for one biryani when the brief needs two.
- **FR-002**: Text that looks like code or log output MUST NOT be spoken or recorded.
  - Covers file names, exception names, identifiers with underscores, brackets, and comparison or assignment signs.
  - `order_agent/controller/speech.py` drops such a sentence. The voice pipeline applies it with Pipecat's `LLMTextProcessor`, between the LLM and the TTS, so the TTS, the context and the transcript all see the cleaned text.
  - Evidence: attempt 2 spoke "oz.py:1: UserWarning: The order is over budget (2900 PKR > 2500 PKR budget)…". The LLM made that up: no such text exists in our code or logs.
- **FR-003**: When the bot cannot order, the reason it states MUST be true. "Over your budget" is not the same as "unavailable". The prompt and the over-budget refusal both say so.
  - Evidence: attempt 1 said biryani was unavailable, when it was over budget.

## Known limits

- FR-002 drops a whole sentence and does not repair it. An unusual but harmless sentence that contains `=` or `_` would also be dropped. In this application, a phone order, such text is never natural speech.
- FR-001 and FR-003 rely on the LLM following its instructions. The code still refuses to confirm an incomplete order.
