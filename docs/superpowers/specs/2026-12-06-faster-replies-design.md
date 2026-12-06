# Faster replies (2026-12-06)

## Why

Awais (the mentor) asked for about 1.5 s from the caller stopping to the bot starting to speak. A voice-mode call
with the real model (20261205-224927) measured a median of 3.9 s in the test harness, about 2.5 s expected in a
browser call; tool turns add a second Gemini request (about 0.9 s). Saif asked for the delay to be cut before the
Monday demo, decided by Claude ("brainstorm it yourself, then go ahead with what you recommend").

## Measured (2026-12-05/06, scratch benchmarks)

| Stage | Now | Free alternative measured |
|---|---|---|
| Speech to text | local Whisper base, 0.58 s median | Groq whisper-large-v3-turbo: 0.19 s, 20/20 amounts; with a menu hint "raita" right in 5/6 lines (0/6 without) |
| First model token | Gemini flash-lite 0.8 s | Groq qwen3.8-27b 0.27 s, but 8000 tokens/min free = ~3 replies a minute: not enough. Keep Gemini. |
| Tool turn | +0.9 s second request | nothing faster on the free tier |
| Text to speech | Kokoro CPU 0.5-1.3 s | Groq Orpheus: needs Saif to accept terms; not measured |

The one slow Groq transcription (3.25 s) was a burst limit (21 requests in seconds); alone the same line took 0.18 s.

## Goals, non-goals, anti-goals

- Goal: every reply starts about 0.4 s sooner (speech to text), and tool turns feel about 1 s sooner.
- Non-goal: changing the model, the rules or the prompt; changing Kokoro.
- Anti-goal: a turn that is lost or much slower when Groq is down or slow; a wrong amount heard; the bot sounding
  repetitive or saying "Okay. Okay,".

## Approaches considered

1. **Groq hosted Whisper with a hedged local fallback (chosen).** Send each utterance to Groq; if Groq has not answered
   within 0.45 s (or fails), also start local Whisper and take whichever answers first. Worst case is about local
   speed plus 0.45 s; usual case 0.2 s with no CPU work.
2. Pipecat's service switcher for STT. Switches only after a service is marked unusable, so a slow or failed request
   loses that turn; no help for slow answers. Rejected.
3. Always race Groq and local. Worst case is local speed, but local Whisper burns the CPU on every turn (Kokoro shares
   it). Rejected in favour of the hedge.
4. A short spoken acknowledgement ("Okay.") when a turn starts with a tool call and nothing has been said yet. Hides
   the second model request. Built second, behind a setting, kept on only if a voice-mode call shows no doubled
   "Okay" and unchanged outcomes.

## Decisions (Claude's calls)

- New setting `ORDER_AGENT_STT` = `groq` or `local`. ~~Default `groq` when a Groq key is set~~ **Default `local`
  since 2026-12-06 (Saif: Groq is for testing, not part of the agent).** The acknowledgement later also required
  something worth noting: see 2026-12-06-natural-conversation-design.md.
- Groq's request uses `verbose_json`, and segments are kept with the same no-speech threshold as local Whisper (0.4).
- ~~The hint prompt is built from the brief~~ **Removed after Saif's browser call (2026-12-06):** for his lines
  starting "There's ...", Whisper returned the hint itself ("Prices in Rs, delivery fee, tax, minimum order."), so
  the bot never heard the answer. A known Whisper habit with prompts; spelling "raita" right is not worth it.
- Empty text from Groq is a valid answer (silence), not a reason to fall back.
- The local model stays loaded, so the fallback has no load delay.
- Privacy: the caller's voice goes to Groq. Saif agreed ("go ahead with what you recommend", after being told).

## Checks

- Unit tests for the hedge (fast remote, slow remote, failed remote, remote slower than local, both failing), the
  segment filter and the hint.
- One voice-mode call with the real model: compare per-turn latency with 20261205-224927; outcome right.
