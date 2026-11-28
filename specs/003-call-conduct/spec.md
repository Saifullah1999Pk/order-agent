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

- **FR-004**: When nothing fits the budget, the bot MUST end the call with one exact line: "I'm sorry, that is over my budget, so I won't order today. Thank you, goodbye." (`OVER_BUDGET_GOODBYE` in `model/rules.py`).
  - The line is given only in the code's over-budget refusals, and only once no optional item can be dropped. Until then, the refusal says to drop the optional item and ask for the new total.
  - The line is NOT in the prompt. When it was, the bot used it instead of dropping the optional raita: `20261128-160901` and `20261128-161948` price_drop_optional.
  - The prompt keeps "never ask for fewer" and the order of steps (optional items, then substitutes, then end), plus "when a tool result gives you an exact line to say, say it exactly, once".
  - Why: in the smoke test, the plain FR-001 instruction did not stop flash-lite asking for fewer. In every observed case, a code refusal came just before.
- **FR-005**: The goodbye line MUST be spoken at most once per call. `SpokenTextGuard` in `controller/speech.py` drops later copies of its sentences; other repeats are kept, because the bot may need to repeat itself. Why: in `20261128-161356`, the LLM said it after every tool round, 2 or 3 times.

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

## Live results after FR-004 and FR-005 (`gemini-3.5-flash-lite`, Ollama judge, read by hand)

- **price_over_budget: correct in 5 of 5 calls** (`20261128-160605` ×3, `161837`, `162550`). Each ended with the exact line, and none asked for fewer.
- **The speech engine spoke the goodbye once per call.** The guard dropped the repeats: 10 in `162239`, 2 in `162550`.
- **happy_path** (`162629`) and **sold_out_substitute** (`161035`) ordered correctly.
- **price_drop_optional, 3 calls:**
  - `162355`: dropped the raita and ordered at Rs 2450. Correct.
  - `162439`: dropped the raita, then the simulator contradicted itself (biryani "Rs 1300" after a Rs 2450 total). The code refused the price as over budget, and the bot ended with the line.
  - `162239`: see H1 below.
- **`gemini-2.5-flash` was ruled out as the bot model** (`20261128-155954`).
  - Its free tier allows **20 requests a day** (`GenerateRequestsPerDayPerProjectPerModel-FreeTier`), and a call takes 5–14, so it cannot run the suite.
  - It also worked out a price itself (2750 ÷ 2 = 1375) in 2 of 3 calls. It never asked for fewer.
  - It is the configured fallback model, so the fallback cannot carry a suite run either.

## Found, not fixed (next steps)

- **H1: a total the restaurant never said was confirmed** (`20261128-162239` price_drop_optional).
  - The restaurant said biryani Rs 1150 each, raita Rs 250, total Rs 2700 including delivery.
  - The bot said the goodbye line, then called `confirm_order(2300)`: the biryani subtotal, without the delivery fee. The restaurant never said 2300.
  - The code accepted it, because the fees were not recorded (total-only) and nothing was unpriced.
  - This is the same class as FR-015 (Rs 2500): `confirm_order` trusts the total the LLM reports.
  - Proposed fix: the quoted total must be a number the restaurant said. The controller already records the restaurant's lines. Real calls go through speech-to-text, which may write amounts as words, so this needs a careful number parser and its own spec.
- **H2: the bot talked on after its goodbye** instead of calling `end_call`, and in H1 went on to confirm. Proposed fix: once the goodbye line is spoken, `confirm_order` is refused.
- **H3: an eval-harness limitation.** In text mode, the simulator and the judge's transcript get the LLM's text before `SpokenTextGuard`. A judged transcript can therefore show repeats (and, in principle, code-like text) that were never spoken. Real calls are not affected.
