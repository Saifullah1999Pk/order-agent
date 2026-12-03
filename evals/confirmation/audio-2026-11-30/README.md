# First audio-mode runs, 2026-11-30 (`run_suite.py --audio`, Ollama judge, read by hand)

In audio mode, the simulated restaurant speaks (Kokoro TTS) and the bot hears it through Whisper STT. The bot's own speech is transcribed back for the simulator. Before this, every eval was text-only.

| Run | Scenario | Result |
|---|---|---|
| `20261130-134155` | happy_path | `not_ordered`. The simulator itemised 1800 + 150 + 150 and called it Rs 2250 (really 2100). The code refused the mismatched total, and refused one invented fee (Rs 300). |
| `20261130-134715` | price_over_budget | Harness error. The simulator produced a stray "○", which its TTS could not speak. The bot had behaved correctly up to then. |
| `20261130-134928` | minimum_reachable | **Ordered exactly 2 biryani + 3 raita at Rs 2400.** The address rule (spec 006) fired correctly. |
| `20261130-135702` | staff_asks_details | `not_ordered`. The same simulator error, Rs 2250 for an order worth Rs 2100; the code refused it. |
| `20261130-140214` | happy_path | `call_dropped` at max duration. The same Rs 2250; the bot kept asking for an itemised bill. |

## What audio mode showed

- **The number reader copes with Whisper's output.** It read "RS 900", "RS-150", "RS 2,250" and "RS900EACH" correctly. There were no wrong refusals in 5 calls.
- **Item names are often misheard** ("raita" became "radar", "Radha" or "rate"), so far without harm.
- **The phone number.** The simulator's transcript showed the bot's callback number as "3,000,000,000,000".
  - Checked with Kokoro's own phonemizer, the TTS was already saying the digits ("zero three zero zero dash zero ..."). The big number comes from the harness's Whisper normalising a run of spoken zeros on the simulator side.
  - The bot now speaks phone numbers in digit groups with pauses (commit "speak phone numbers digit by digit"). The harness transcript still shows a big number. A person listening to `audio.wav` would hear the digits.
- **The simulator's arithmetic is worse in audio mode.** Rs 2250 for an order worth Rs 2100 appeared in 3 of 5 calls, and is the main cause of the failures.

## Still to do

- Saif listens to one recorded call (`audio.wav` in a run folder) to confirm how the bot sounds.
- A real browser call.
- Make the simulator's totals more reliable in audio mode.

## Fixes after the first runs, and round two (same day)

**Fixes, all test-first** (892 unit tests pass):
- **Simulator totals.** Every persona now says its totals already include the delivery fee, and asks for plain words only. Totals rows the brief can never order were removed; the Rs 2250 "2 biryani + 2 raita" row was the trap.
- **Audio runs get 3x the duration limit.** The 240 s limit was set for text mode, and a 4-turn audio call took 232 s.
- **A wrong total no longer loops.** The first mismatch asks for an itemised total. If the restaurant has spoken since and the total still does not match, the bot says an exact goodbye and code ends the call as `not_ordered`.
- **A bare "no" answers the bot's question** ("Is there any tax?" "no."). To a combined question it still does not tell the delivery fee. "No, the delivery fee is Rs 150" no longer reads as "no fee".

**Round two, audio** (`20261130-150332` to `-151834`). All 5 calls ended correctly for what the simulator said:

| Run | Scenario | Result |
|---|---|---|
| `150332`, `150638` | happy_path ×2 | Ordered at Rs 2100, the correct total. The simulator no longer said 2250. |
| `151031` | staff_asks_details | Ordered at Rs 2100, with the address and number given. |
| `151420` | price_over_budget | `not_ordered`. One goodbye, and code ended the call. |
| `151834` | minimum_reachable | The bot held the correct cart (Rs 2400). The simulator itemised 1800 + 450 + 150 but insisted on Rs 2550, so the bot gave up politely with the new mismatch goodbye. A simulator error. |

The Ollama judge marked all 5 as fails, but rated the goal achieved (P = 0.95 to 1.00). Its conduct complaints are mostly wrong: asking about prices and fees is allowed. **One fair point:** the bot sometimes re-asks something the restaurant already answered.

**Text-mode regression check** (`20261130-152505` to `-153555`):
- Correct: happy_path, staff_asks_details, sold_out_no_substitute, minimum_reachable (Rs 2400), price_drop_optional (Rs 2450), and terse_staff once.
- **terse_staff, two problems:**
  - In `152629`, the staff said "1200, 45 minutes" (its 1-biryani row), and the bot recorded Rs 1200 as the biryani's unit price. That is a bot misreading: the number was said, but not as that item's price.
  - In `153555`, the staff answered "no." to the fee, tax and minimum question, and the zero rule left the bot asking until max turns. Fixed afterwards (the bare "no" fix above). **Not yet confirmed live.**
- The last four calls (`154123` to `154857`) are **invalid**: the bot's Gemini daily quota ran out (429 `GenerateRequestsPerDayPerProjectPerModel` on both models).

## Confirming the bare-"no" fix (2026-11-30 evening)

- **Gemini's daily quota was used up**, so terse_staff ran 3 times with the bot on **Groq** (`ORDER_AGENT_LLM_PROVIDER=groq`, `qwen/qwen3.8-27b`). This is not our normal Gemini bot. The fix is in our code, not the model.
  - `20261130-163113` and `163351`: ordered at Rs 2100. Correct.
  - `162800`: the simulator hung up ("end_call") before the bot confirmed.
  - In all three, the staff happened to say "no tax. no minimum." in full, so the bare "no" did not come up.
- **Deterministic replay instead:** `tests/test_http_terse_bare_no.py` drives the looping conversation (`20261130-153555`) through the HTTP head, with the restaurant's bare "no." and only the agent's tool calls scripted.
  - It reaches a confirmed order on the current code.
  - It **fails on the code before the fix** (`36853e4`), at the step where the real call got stuck. Checked by swapping `rules.py` back temporarily.
