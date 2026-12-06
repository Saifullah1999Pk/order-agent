# A more natural phone conversation (2026-12-06)

## Why

Saif's second browser call (report 20261206-165203) "doesn't seem natural". He played the restaurant: biryani 300
each, raita 50, delivery 100 (= Rs 750), then said the total was 900. The code caught the wrong total, but the bot
could not say the right one, so it went round in circles ("check my order", "itemise it", "the total again?") and
then gave up. The short "Okay." fired on every tool turn, including after "what would you like to order?", and once
came out as "Alright. Okay.". The wording was stiff ("Could you please ..." in almost every sentence, one long list
question).

Saif's decisions: the bot says the right total when the restaurant's is wrong (the code already works it out, which
is how it detects the mismatch); the bot sounds like a customer in Pakistan, short and casual with the odd "ji" or
"acha" ("Pakistani style for now"); approach 1 below. Urdu comes later, as its own project.

## Goals, non-goals, anti-goals

- Goal: a wrong total is settled in one natural exchange: the bot says the total the code worked out, with the sum.
- Goal: the bot talks like a regular customer in Pakistan: short sentences, one question at a time, the odd "ji" /
  "acha", no "Could you please" on every line.
- Goal: the quick acknowledgement only where a person would say one, and never doubled.
- Non-goal: Urdu sentences (later project); changing the rules, budgets or the closing lines the code listens for.
- Anti-goal: the bot saying any total the code did not work out; a confirmed wrong total; Urdu words the voice
  mangles; slower replies.

## Approaches considered

1. **New speaking rules + the code's total in the refusal + a smarter acknowledgement (chosen).** Testable offline
   piece by piece; keeps the speed gain.
2. Same speaking rules, no acknowledgement at all. Simplest, but writing-down turns go back to about 3 s of silence.
3. The model acknowledges in its own words before calling a tool ("Acha, 300 each"). Most natural when it works, but
   in every call so far this model sent tool calls with no words, so it is unreliable and hard to test before Monday.

## What changes

1. **The wrong total.** On the first mismatch (every item priced, fees known, restaurant total differs), the
   refusal gives the bot the code's total, the sum, and a line to say, e.g. "I make it 750: two biryani at 300,
   raita 50 and delivery 100. Can you check?". If a quantity explains their number ("900 is four raita"), the line
   says so ("I only want one raita"). Then:
   - they say the code's total: confirm_order passes as now;
   - they give a changed price: the bot records it (price_corrected), the code re-sums, confirm as now (budget
     still checked);
   - they repeat a different total: the existing polite decline, said once.
   The rule stays narrower, not gone: the bot may say only a total the code gave it (the tool result has it).
   Totals given without every price (the restaurant only said a total) keep today's handling.
2. **Speaking rules (prompt).** Talk like a regular customer in Pakistan on the phone: short plain sentences, one
   question at a time, an occasional "ji" or "acha" (not every line), no "Could you please" / "I would like to" on
   every sentence. The single fee/tax/minimum question becomes short ("Any delivery charge, tax or minimum
   order?"). Rules about tools, brief, budget and closing lines are unchanged.
3. **The acknowledgement.** Said only when the restaurant's last line gave something to note: an amount, a time, a
   "no fee/tax/minimum", or an item being unavailable. Never after a plain question ("what would you like?").
   Words: "Acha.", "Okay.", and "Ji." only if the voice says it well; never the same word twice in a row. If the
   model's next sentence is only a filler ("Okay.", "Alright.", "Sure."), it is dropped.

## Checks

- Unit tests for each change (mismatch line and flow, acknowledgement trigger and words, filler drop, prompt).
- The voice: synthesise "Acha.", "Ji.", "Theek hai." and a few sample lines with Kokoro and read them back with
  Whisper; any word that comes back wrong is not used.
- Replay of all saved calls: decisions unchanged except the mismatch refusal text.
- Live single-turn tests (14) and a new one for the wrong-total moment from this call.
- One voice-mode call, then a scored run (11 calls) on the final code, before the demo.
