# Implementation Plan: Deepgram Speech Recognition

**Branch**: `feat/deepgram` (stacked on `feat/telephony`) | **Date**: 2026-12-17 | **Spec**: [spec.md](spec.md)

## Summary

A setting, `ORDER_AGENT_STT=local|deepgram`, picks the LiveKit agent's recogniser. `deepgram` means Deepgram Nova-3 through LiveKit Cloud's gateway (`livekit.agents.inference.STT`, already in the pinned `livekit-agents` 1.9.1), with the job's dish names as key terms, inside LiveKit's `stt.FallbackAdapter` with local Whisper second. The "caller is still speaking" signal that holds replies (`hold.py`) is fed by either recogniser. The usual text fixes apply to both. The agent can save the caller's audio, and `compare_stt.py` scores both recognisers on the same audio. The default changes to `deepgram` only if SC-001 and SC-002 are met. (2026-12-18: Saif made it the default with SC-001 and SC-002 met in part; see the spec's Results.)

## Technical Context

Python 3.12, `livekit-agents` 1.9.1 (pinned). **No new dependency**: the gateway STT uses the same `LIVEKIT_URL`, `LIVEKIT_API_KEY` and `LIVEKIT_API_SECRET` the agent already has. Word error rate is computed by our own small function (no `jiwer`). Windows 11 for development, Ubuntu on the trial server.

## Constitution Check

| Principle | Result |
|---|---|
| I Headless MVC | PASS: all changes are in `heads/livekit/`, `heads/shared/` and `config.py`. Jobs keep giving one hint string; the key terms are read from it in the head. |
| II The LLM talks, code decides | PASS: unchanged; price checks read the recogniser's text as today |
| III Test-first | PASS: fakes for the gateway STT and its events; no network in unit tests |
| IV Evidence over judgement | PASS: the comparison scores recordings against checked reference text and the robot's known lines |
| V Free, safe, honest | PASS: free gateway credit with a hard cap; minutes logged per call; the comparison states its use before it starts |

## Design

**Setting (`config.py`).** `stt: Literal["local", "deepgram"]`. The old `groq` value (feature 011, never built on LiveKit) belongs to the Pipecat head's `fast_stt.py`; it stays valid there, and the LiveKit head refuses it with a plain message. `ORDER_AGENT_DEEPGRAM_MODEL` defaults to `deepgram/nova-3`.

**Key terms (`heads/shared/hearing.py`).** `hint_terms(hint) -> list[str]` turns "Restaurant order: chicken tikka, naan." into `["chicken tikka", "naan"]`, at most 100 terms and 1,200 characters (the gateway's limit).

**Building it (`session_factory.py`).** `build_stt(settings, job, models)`:
- `local`: today's `whisper_for_job(...)`, unchanged.
- `deepgram`: `RecogniserChain(stt.FallbackAdapter)` over `[inference.STT(model, language="en", extra_kwargs={"keyterm": terms, "smart_format": True, "numerals": True}), whisper_for_job(...)]`, with the session's VAD for Whisper. The chain carries the one `caller_speech` that both feed.

**"Still speaking" with a streaming recogniser (`agent.py` `stt_node`).** The agent's `stt_node` passes every event through and:
- feeds `CallerSpeech` for streaming recognisers: the first interim words start a recognition, and the final transcript ends it. Whisper keeps feeding it from inside, as today, so nothing changes on `local`.
- applies `as_rupees` and the number reading to Deepgram's final text. The Whisper-only filters (prompt echo, silence phantoms) stay inside `WhisperSTT`.
- records which recogniser produced each final transcript, for the log (FR-005).

**Fallback (FR-003).** `FallbackAdapter` moves to Whisper when the gateway errors or refuses (credit used up: 429). The switch is logged at warning level with the reason. The adapter's own recovery check is left at LiveKit's default.

**Minutes used (FR-005).** The session's `metrics_collected` STT metrics give the audio seconds per request. The agent adds them up and logs one line at the end of the call: `Deepgram used 74.2 s of audio (gateway)`.

**Saving the caller's audio (FR-006).** With `ORDER_AGENT_SAVE_AUDIO=<folder>`, `stt_node` also writes the caller's audio for the whole call, as 16 kHz mono WAV, to `<folder>/<call id>.wav`, plus a `.txt` of the final transcripts with their times and recogniser. Off by default. `recordings/` is already git-ignored.

**Comparison (`compare_stt.py`, root; logic in `order_agent/evaltools/stt_compare.py`).**
- Audio sets: `recordings/*.wav` with `recordings/reference/*.txt`; the same converted to phone quality (8 kHz, μ-law and back, in numpy); `voices/*.wav` with their script lines; and any saved call audio with a reference file.
- Whisper runs locally with the hint. Deepgram runs through the gateway, streaming the file faster than real time. The script prints the minutes it will use and asks for `--yes`.
- Scores: dish names right (menu names found in the reference), numbers right (each number in the reference), word error rate (our own word-level edit distance), and disagreements listed per clip.
- Delays: `--logs` reads `Turn latency part:` lines from call logs (STT and reply medians per recogniser).
- Writes `evals/results/stt-<date>.md` (ignored) and prints the summary that goes into the PR.

**Reference text.** `recordings/reference/` (ignored, like the recordings) holds my draft of each of Saif's 25 clips. The comparison lists only the clips where the recognisers disagree, for Saif to confirm.

## Testing

- Unit: settings; `hint_terms`; `build_stt` for both values and the refusal; `stt_node` with a fake streaming STT (CallerSpeech pending while interim words exist, rupees on final text, the recogniser recorded); fallback with a fake failing primary; the minutes line; audio saving; the scoring functions, checked by hand on small cases.
- Live, with Saif's OK where it uses credit (all gateway use counts toward SC-006's 120 minutes):
  1. one robot order on the server's test copy with `deepgram` (about 2 min);
  2. `compare_stt.py` on the four sets (about 15 min of audio in total);
  3. the robot order and failed-call cases with `deepgram` (about 10 min), and 3 calls with a broken gateway model name for SC-004 (Whisper only, no credit);
  4. with the winner on the server: Saif's Linphone order with audio saving on.
- No `run_suite.py` run (Ollama) is needed: the conversation logic doesn't change.
