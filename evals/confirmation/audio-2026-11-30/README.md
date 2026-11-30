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
