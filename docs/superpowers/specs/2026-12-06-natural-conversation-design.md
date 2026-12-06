# A more natural phone conversation (2026-12-06)

## Why

Saif's second browser call (report 20261206-165203) "doesn't seem natural". He played the restaurant: biryani 300
each, raita 50, delivery 100 (= Rs 750), then said the total was 900. The code caught the wrong total, but the bot
could not say the right one, so it went round in circles ("check my order", "itemise it", "the total again?") and
then gave up. The short "Okay." fired on every tool turn, including after "what would you like to order?", and once
came out as "Alright. Okay.". The wording was stiff ("Could you please ..." in almost every sentence, one long list
question).

Saif's decisions: the bot says the right total when the restaurant's is wrong (the code already works it out, which
is how it detects the mismatch); a smarter acknowledgement. He first chose a "Pakistani style" (short, casual, the
odd "ji" or "acha"), then dropped it: "dont change the talking style if it can lead to a lot of complications"
(prompt rewording can change behaviour, and the American voice may mangle Urdu words). Urdu is a later project.

## Goals, non-goals, anti-goals

- Goal: a wrong total is settled in one natural exchange: the bot says the total the code worked out, with the sum.
- Goal: the quick acknowledgement only where a person would say one, and never doubled.
- Non-goal: the speaking style (unchanged); Urdu (later); the rules, budgets and the closing lines the code listens
  for.
- Anti-goal: the bot saying any total the code did not work out; a confirmed wrong total; slower replies.

## Approaches considered

1. **The code's total in the refusal + a smarter acknowledgement, style unchanged (chosen).** Mostly code, testable
   offline; one narrow prompt edit about totals.
2. Also a new "Pakistani style" speaking rule. Dropped by Saif: risk of side effects.
3. The model acknowledges in its own words before calling a tool. Unreliable with this model; hard to test.

## What changes

1. **The wrong total.** On the first mismatch (every item priced, fees known, restaurant total differs), the
   refusal gives the bot the code's total, the sum, and a line to say, e.g. "I make it 750: two chicken biryani at
   300, raita 50 and delivery 100. Could you check?". If a quantity explains their number ("900 is four raita"), the
   line adds it ("I only want one raita"). Then:
   - they say the code's total: confirm_order passes as now;
   - they give a changed price: the bot records it (price_corrected), the code re-sums, confirm as now (budget
     still checked);
   - they repeat a different total: the existing polite decline, said once.
   The rule stays narrower, not gone: the bot may say only a total a tool result gave it. The prompt's total rules
   change only that far. Totals given without every price keep today's handling.
2. **The acknowledgement.** Said only when the restaurant's last line gave something to note: an amount, a time, a
   "no fee/tax/minimum", or an item being unavailable. Never after a plain question ("what would you like?").
   Words "Okay." and "Alright.", alternating. If the model's next sentence is only a filler ("Okay.", "Alright.",
   "Sure."), it is dropped.

## Checks

- Unit tests for each change (mismatch line and flow, acknowledgement trigger, filler drop, prompt wording).
- Replay of all saved calls: decisions unchanged except the mismatch refusal text.
- Live single-turn tests (14) and a new one for the wrong-total moment from this call.
- One voice-mode call, then a scored run (11 calls) on the final code, before the demo.
