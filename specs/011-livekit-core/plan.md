# Implementation Plan: LiveKit Voice Core with Pluggable Jobs

**Branch**: `feat/livekit-core` | **Date**: 2026-12-10 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `specs/011-livekit-core/spec.md` (approved, incl. "Decisions After Review")

## Summary

Split today's `CallController` into a generic **call session** (controller layer) and a pluggable **job**
(new `jobs/` layer); rewire the Pipecat head onto it with zero behaviour change; then add a second voice head on
**LiveKit Agents 1.9.1** that runs any job: local Whisper and Kokoro as custom LiveKit STT/TTS, Gemini through
LiveKit's Google plugin, LiveKit's turn detector, interruption handling, transcription forwarding and preemptive
generation, and a new vendored-JS page that joins a room with a 60 s join pass from the existing web app. The agent
reports call start/end to the web app over a local callback so the one-call slot spans both stacks. Ships in three
PRs (Decision 5): Stage 1 core split + LiveKit head + restaurant job; Stage 2 help-line job; Stage 3 provider
switching + stack comparison. Research: [research.md](research.md).

## Technical Context

**Language/Version**: Python 3.12 (uv); browser ES modules, no build step

**Primary Dependencies**: existing `pipecat-ai==1.17.0` (unchanged), FastAPI/uvicorn (runner app); new
`livekit-agents[google,silero]==1.9.1`, `livekit-api==2.0.1` (resolve together with today's lock, R0);
`faster-whisper` 1.2.1 and `kokoro-onnx` 0.6.1 (already locked); vendored `livekit-client` 2.26.3; Stage 3 adds
`livekit-plugins-groq==1.9.1`

**Storage**: JSON report files in `reports/` (unchanged format for the restaurant job); eval results in `evals/results/`

**Testing**: pytest + pytest-asyncio; no network in unit tests (fake LLM stream, fake LiveKit API client, in-memory
callbacks); `replay_calls.py` offline replay; `run_suite.py` scored runs (Pipecat and `--stack livekit` text mode)

**Target Platform**: Windows 11 (dev, first-class), Ubuntu 24.04 x86_64 Oracle trial server (AMD EPYC, VM.Standard.E5.Flex, 4 vCPU, 16 GB);
LiveKit Cloud Build plan or local `livekit-server --dev`

**Project Type**: voice agent service: headless core + two voice heads + web app serving pages and APIs

**Performance Goals**: SC-003 median caller-stop → agent-speech wait ≤ Pipecat median + 10% on the same scripted
calls; models load once per agent process

**Constraints**: one call at a time across both stacks; free services only (Build plan hard cap, v1-mini local turn
detector, no LiveKit Inference/Krisp); secrets only in `.env`; synthetic data; model/controller/jobs import no
Pipecat, LiveKit or web framework

**Scale/Scope**: 1 concurrent call; ~2,500 call-minutes/month inside the free WebRTC participant allowance (R13);
2 jobs (restaurant order, help line); 1 new page

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-checked after Phase 1 design (below).*

| Principle / constraint | Gate | Pre-design | Post-design |
|---|---|---|---|
| I Headless MVC | controller and jobs import no framework; heads thin; dependencies inward (heads → jobs → controller → model) | PASS | PASS (after analysis C1: the registry's page data and request parsing moved from `heads/shared` into `jobs/restaurant_order`): `tests/architecture.py` gains layers `jobs`, `heads/livekit`, `heads/shared`; bridge is a pure event translation (contracts/job-interface.md) |
| II LLM talks, code decides | every tool call validated in code; refusals explain; Decimal money | PASS | PASS: tools stay `Job.dispatch`; help-line answers via a lookup tool + a code-level spoken price guard (Decision 4); MCP tools would go through job validators, not LiveKit's native MCP (R17) |
| III Test-first | RED → GREEN; refactor keeps suite green without weakening; test edits have reasons; no network in unit tests | PASS | PASS: Stage 1a gate (full suite + replay + scored run); test diffs limited to import paths ("module moved") |
| IV Evidence over judgement | report checks override judges; simulator/quota faults labelled; numbers trace to evidence | PASS | PASS: `--stack livekit` reuses `check_report_full`, `settle_*`, same judge; comparison from committed logs |
| V Free, safe, honest | free only; secrets in `.env`; scrub evidence; synthetic data | PASS | PASS: Build plan hard cap, local dev server, v1-mini, browser noise suppression; join pass carries no secret; callback token in `.env` |
| Tech: Python 3.12 + uv, Pipecat pinned, Windows first-class, local speech, LLM via factories | | PASS | PASS: Windows `livekit-server` zip and THREAD executor (R1); Whisper/Kokoro default; Gemini via settings |
| Workflow: Spec Kit, own branch + review per change, public actions need OK | | PASS | PASS: one PR per stage, each reviewed; no push/merge without Saif's OK |

Follow-up (not blocking): after Stage 1, amend the constitution (MINOR) to name the `jobs` layer in Principle I,
via `/speckit-constitution` with Saif's OK.

## FR-012 mapping: what LiveKit replaces, what stays ours (Saif's guidance)

| Behaviour today (Pipecat) | On LiveKit | Why (research) |
|---|---|---|
| Silero VAD `stop_secs` decides end of turn | **LiveKit** `inference.TurnDetector("v1-mini")` + LiveKit's default endpointing for its audio turn detector (0.3/2.5 s; 0.5/3.0 s with VAD alone, research R2 correction), Silero VAD for segments | local, free, audio-aware (R6); `vad` fallback setting |
| Spoken-text tracking on barge-in (spec 006 fix) | **LiveKit** interruption (`vad` mode, false-interruption resume); transcript line = LiveKit's truncated assistant message | LiveKit cuts the message to played audio (R5); adaptive mode is metered |
| RTVI `BotOutput`/`UserTranscript` to the page | **LiveKit** `lk.transcription` text streams | built in (R8) |
| Clause-by-clause Kokoro | **Ours, inside LiveKit**: clause tokenizer given to LiveKit's TTS stream adapter; plus **LiveKit** preemptive LLM generation | Kokoro has no streaming input; measured win (R11, R16) |
| "Okay." while tools run | **Ours** (policy is a business choice), spoken with `session.say(add_to_chat_ctx=False)` | `with_filler` fits slow tools, not the follow-up LLM wait (R16); open item O1 |
| Empty-reply nudges, opening line | **Ours** (generic session timers) | `user_away_timeout` detects a silent caller, not an empty LLM reply (R4) |
| Dropping code-like text, phone-number spelling, goodbye lines once | **Ours** (generic filter + job once-lines), applied in `Agent.llm_node` per sentence | business rules (spec 003/009); filtering before both TTS and transcript |
| Recognising goodbye lines → end call | **Ours** (job once-lines `on_said`) | order rules stay in core |
| Hint-echo and Whisper phantom drop | **Ours** (shared helpers) inside the custom Whisper STT | Whisper-specific (R11) |
| Recording only what was said when interrupted | **LiveKit** truncation + our per-sentence `agent_spoke()` for state | R5 |
| Latency logger | **LiveKit** `ChatMessage.metrics` (e2e, EOU, STT, TTFT, TTFB) logged in our line format | comparable with `turn_latencies()` (R15) |
| Eval transport (text mode) | **LiveKit** text-only `AgentSession` (no room) + our persona loop and judge | Simulations are Cloud-only and would break comparability (R10) |
| Noise cancellation | browser WebRTC suppression; **not** LiveKit Krisp/ai-coustics | paid / Cloud-only (R14) |
| Whisper + Kokoro speech | **Ours** as custom LiveKit STT/TTS | LiveKit Inference credits are trial-sized (R11) |
| plan_order, spoken-number grounding, all order rules | **Ours** (restaurant job + model) | Principle II |

## Project Structure

### Documentation (this feature)

```text
specs/011-livekit-core/
├── spec.md, plan.md, research.md, data-model.md, quickstart.md
├── contracts/   job-interface.md, join-pass.md, agent-callbacks.md, page-agent-messages.md, page-data.md
├── checklists/requirements.md
└── tasks.md     (Phase 2, /speckit-tasks)
```

### Source Code (repository root `order-agent/`), by stage

```text
order_agent/
├── model/
│   └── menu_lookup.py                 [S2] pure dish/price lookup in a Restaurant file
├── controller/                        generic core
│   ├── job.py                         [S1a] Job protocol, Opening, OnceLine
│   ├── session.py                     [S1a] CallSession (generic part of CallController)
│   ├── speech.py                      [S1a] generic filter only (code-like, phone numbers, once-lines mechanism)
│   ├── tools.py / toolspecs.py        [S1a] ToolOutcome (+end), ToolSpec only
│   └── nudge.py                       unchanged
├── jobs/                              [S1a] new layer
│   ├── registry.py                    job descriptors (page data, request parsing, factory)
│   ├── restaurant_order/              call.py (CallController façade), job.py, dispatcher.py, toolspecs.py,
│   │                                  prompt.py, acknowledge.py, lines.py, result.py, hint.py,
│   │                                  page.py (restaurant_for_page), request.py (menu_request)   (moved, unchanged logic)
│   └── help_line/                     [S2] job.py, tools.py (lookup_menu), guard.py (spoken prices), report.py
├── heads/
│   ├── shared/                        [S1b] framework-free: call_slot.py, call_request.py (karachi_now, briefs),
│   │                                  hearing.py (echo/phantom), clauses.py, gemini_probe.py (old modules re-export;
│   │                                  page data and request parsing live in jobs/restaurant_order, see analysis C1)
│   ├── voice/                         Pipecat head [S1a] import rewiring only; page unchanged
│   ├── http_api/                      [S1a] store.py import rewiring only
│   └── livekit/                       [S1c] new head
│       ├── __main__.py, server.py     AgentServer, setup_fnc preload, on_request + entrypoint
│       ├── agent.py                   JobAgent: instructions, runtime tools, llm_node spoken-text wrapper
│       ├── bridge.py, hooks.py        events → CallSession; inject / hangup
│       ├── tools.py                   ToolSpec → raw_schema tool, ToolOutcome → ToolResult
│       ├── local_stt.py, local_tts.py Whisper STT, Kokoro TTS + clause tokenizer
│       ├── session_factory.py         AgentSession from Settings [S1c: turn switch, O3 fallback; S3: STT/TTS provider switches]
│       ├── latency.py, callbacks.py   turn-latency lines; call-start/end client
│       ├── textmode.py                room-less text session for SC-001
│       ├── web.py                     join pass, /livekit page, /api/livekit/jobs, internal callbacks (livekit.api only)
│       └── page/                      index.html, app.js, style.css, vendor/livekit-client.esm.mjs, vendor/LICENSES.txt
├── config.py                          [S1c] LiveKit + callback settings; [S3] stt/tts/turn provider names
bot.py                                 [S1c] registers heads.livekit.web routes on the runner app
run_suite.py                           [S1c] --stack livekit
livekit_textsim.py                     [S1c] harness: persona loop + judge around textmode.py
compare_stacks.py                      [S3] per-stage latency + outcome report for both stacks
tests/                                 test_jobs_*.py, test_livekit_*.py, test_join_pass.py, test_callbacks.py,
                                       test_help_line_*.py, test_compare_stacks.py; architecture.py gains 3 layers
```

**Structure Decision**: single project, layered packages. Stage 1 is one PR in three gated steps: **S1a** core
split + Pipecat/HTTP rewiring (zero behaviour change, gate A in quickstart), **S1b** head-neutral helpers to
`heads/shared/` (still zero change), **S1c** LiveKit head, web parts, generic page, text-mode suite (gate B).
**S2** touches only `jobs/help_line/`, `model/menu_lookup.py`, the registry and tests (SC-004 diff check).
**S3** adds provider settings, the Groq STT option with LiveKit's `stt.FallbackAdapter` to local Whisper, one
free alternative TTS option (chosen in Stage 3 from the pinned LiveKit plugins, recorded as research R18, with
`tts.FallbackAdapter` to Kokoro; FR-006 voice swap, analysis G1), and `compare_stacks.py`. Deploy files stay in `oracle-tools/` (off GitHub).

## Key design points

- **Job hooks** (data-model.md): role, opening, instructions, tool specs, dispatch, nudge text, spoken-text hook,
  once-lines, acknowledgement policy, STT hint, report, result card, page data. The restaurant job reproduces
  today's texts byte for byte; `CallController` stays as its façade so `http_api` and tests keep their API.
- **Spoken text on LiveKit**: `JobAgent.llm_node` wraps the default node, passes tool-call chunks through, splits
  content into sentences, and applies generic filter (code, then phone) → `job.spoken_text()` → acknowledgement rewrite → once-lines →
  `agent_spoke()`; so a dropped sentence is neither spoken, shown, nor kept in context (spike verified the hook).
- **Ending**: job end (tool or once-line) → reply → report → `hangup()` = result card text stream →
  `shutdown(drain=True)` → `delete_room()` → call-end callback (contracts).
- **Errors**: LiveKit unreachable or quota refused → join pass 503 with a plain message, slot released; agent not
  running → reservation expires after 20 s; caller leaves → `call_dropped` report + call-end; unrecoverable LLM
  error → job's fixed unavailable line via TTS, then `call_dropped` report.
- **SC-001 on LiveKit**: `livekit_textsim.py` (one process per attempt) runs the job in a room-less text session,
  plays the same persona text and simulator model, writes Pipecat-format `conversation.json`, judges with
  `EvalSimulationJudge`, and `run_suite.py` scores the report with today's code.
- **FR-013**: SIP caller = SIP participant + dispatch metadata, no job change; MCP tools = a job whose specs and
  dispatch wrap an MCP client with code validators (R17).

## Risks and open items

Open items O1-O4 in research.md (say-ordering of "Okay.", Gemini tool calling through the plugin, v1-mini accuracy
on the 4-vCPU x86 server, Cloud signup card). Other risks: two voice frameworks in one venv (resolution verified; pin both);
tests that monkeypatch `controller.session.write_report` keep working because `session.py` still calls
`write_report`; LiveKit `max_tool_steps` raised to 10 (default 3 would cut plan + add rounds).

## Complexity Tracking

No constitution violations. Accepted complexity, recorded for review:

| Addition | Why needed | Simpler alternative rejected because |
|---|---|---|
| New `jobs/` layer between heads and controller | FR-003/FR-004: the core may hold no job rules; two jobs now, tax assistant next | keeping restaurant code in `controller/` would make every new job edit the core (fails SC-004) |
| `heads/shared/` layer | both heads need the call slot, call request, Whisper hygiene and clause split without importing each other's framework | importing `heads.voice` from the LiveKit head would pull Pipecat into the agent process |
| Harness `livekit_textsim.py` imports `pipecat.evals` and the LiveKit head | reuses the same persona text and judge, so SC-001 compares like with like | LiveKit Simulations are Cloud-only with a different judge; an RTVI bridge re-implements Pipecat's eval wire |
