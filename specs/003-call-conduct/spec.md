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

## Live smoke test after the change (`evals/results/20261128-002851`, `20261128-003148`; Ollama judge, read by hand)

- **FR-002 works without side effects.** In 6 calls, no sentence was dropped and every call ran normally. happy_path placed the order in 3 of 3 calls. The differing totals (1950, 2250) were the local simulator's mistakes, and the bot confirmed what the restaurant said.
- **FR-001 is not effective with `gemini-3.5-flash-lite`.** In price_over_budget attempt 3, right after the new refusal ("never ask the restaurant for fewer"), the bot asked for "one chicken biryani instead". The code still refused that add, and no order was placed.
- **The FR-014 prompt rule was also ignored.** The bot recorded a delivery fee of 0 after "Rs 2750, which includes delivery" in 2 of 3 price_over_budget calls.
- **A side effect of FR-015.** A price the bot works out itself and claims (attempt 3: `set_price(1375)` = 2750 ÷ 2) is locked like a stated one, even though it is refused as over budget. The code cannot tell the two apart, because it cannot hear the call.
- **Conclusion.** Instructions alone do not change these behaviours in this model. Next options, not yet decided:
  - Give the bot an exact line to say when it must end over budget.
  - Test the stronger `gemini-2.5-flash` as the bot model, if its free quota allows.
  - Accept these as known limits. The code-level checks keep every order honest.
