# Phase 0 Research: LiveKit Voice Core with Pluggable Jobs

Date: 2026-12-10. Versions read: `livekit-agents` 1.9.1 (latest on PyPI), `livekit-plugins-google|silero|turn-detector` 1.9.1,
`livekit-api` 2.0.1, `livekit` (rtc) 1.2.1, `livekit-client` (npm) 2.26.3, `livekit-server` v1.14.0.
Source citations are `package: path:line` inside the installed wheels (read in a throwaway venv, not the project).
Docs were fetched as markdown (`<page>.md`). A spike (`AgentSession` in text mode with runtime-built tools and an
`llm_node` filter, scripted fake LLM) ran green; it is described under R3/R10, not committed.

Dependency check: `uv pip compile` of today's `pyproject.toml` dependencies plus `livekit-agents[google,silero]==1.9.1`
and `livekit-api==2.0.1` resolves (openai 3.66, google-genai 3.9.0, numpy 2.5, onnxruntime 1.32). Wheels exist for
win_amd64 and manylinux aarch64 for `livekit`, `livekit-local-inference`, `livekit-blingfire`. Correction (2026-12-10):
the Oracle trial server is x86_64 (AMD EPYC, VM.Standard.E5.Flex, 4 vCPU, 16 GB), not ARM; the manylinux x86_64
wheels are re-checked by a linux x86_64 resolution in tasks.md (Stage 1 dependency task).

---

## R1. Agent server, entrypoint and dispatch

- **Decision**: one `AgentServer` with one `@server.rtc_session(agent_name="order-agent")` entrypoint, run by
  `livekit.agents.cli` (`dev` locally, `start` on the server). Explicit dispatch only: the web app creates the room and
  a dispatch (`CreateAgentDispatchRequest(agent_name, room, metadata=<call request JSON>)`) when it issues a join pass.
  `setup_fnc` preloads Whisper, Kokoro, Silero VAD and the turn detector once per process; `num_idle_processes=1`.
- **Rationale**: explicit dispatch means a room nobody asked for (e.g. a reused join pass, R7) gets no agent.
  `AgentServer.__init__` reads `LIVEKIT_URL/LIVEKIT_API_KEY/LIVEKIT_API_SECRET` (`livekit-agents: worker.py:362-364`);
  `agent_name` enables explicit dispatch (`worker.py:231-232`); one entrypoint per server (`worker.py:541-545`).
  Windows defaults to the THREAD executor, Linux to PROCESS (`worker.py:138-142`); the prod default prewarms one
  process per CPU (`worker.py:325-327`), which would load the speech models four times, hence `num_idle_processes=1`.
- **Alternatives**: automatic dispatch (every room gets an agent; rejected: reused passes would start calls);
  dispatch embedded in the token's room config (rejected for the same reason).

## R2. AgentSession options we set

- **Decision**: `AgentSession(stt=WhisperSTT, vad=silero.VAD, llm=google.LLM, tts=KokoroTTS,
  turn_handling={turn_detection: inference.TurnDetector(version="v1-mini"), interruption: {mode: "vad",
  resume_false_interruption: True}, preemptive_generation: {enabled: True, preemptive_tts: False}},
  max_tool_steps=10, user_away_timeout=None)`; `RoomOptions(close_on_disconnect=True)`.
- **Evidence**: constructor `agent_session.py:423-468`; `max_tool_steps` defaults to 3 (`:437`), too low for
  plan_order + several add_item rounds (Pipecat has no cap); option defaults in `voice/turn.py:129-300`
  (endpointing 0.5/3.0 s, interruption min 0.5 s, false-interruption resume after 2.0 s, preemptive LLM on).
  `close_on_disconnect` (`voice/room_io/types.py:128`).
- **Correction (2026-12-11, T044)**: with the audio turn detector (a streaming detector) LiveKit fills unset
  endpointing keys from its streaming defaults, min 0.3 s / max 2.5 s (`voice/turn.py:157-162,324-328`); 0.5/3.0 s
  apply with VAD alone. We keep LiveKit's defaults (not overridden); SC-003 runs will show whether that needs tuning.

## R3. Our framework-free tools as LiveKit tools

- **Decision**: build tools at runtime from each `ToolSpec`: `function_tool(handler, raw_schema={"name",
  "description", "parameters": {"type": "object", "properties", "required"}})` with
  `async def handler(raw_arguments: dict, ctx: RunContext)`. The handler calls `CallSession.perform()` and returns
  `ToolResult(outcome.as_payload(), reply_required=outcome.run_llm)`.
- **Evidence**: raw-schema tools `llm/tool_context.py:391-449`; `raw_arguments` injection `llm/utils.py:770-776`;
  `ToolResult.reply_required` (`tool_context.py:135-151`) maps one-to-one onto `ToolOutcome.run_llm=False` for a
  successful `end_call`. Spike: the fake LLM saw both runtime tools, `add_item` ran with its raw arguments, and after
  `end_call` with `reply_required=False` no further LLM request was made.
- **Alternatives**: `@function_tool` per Python function (rejected: copies schemas, not data-driven, so a new job or
  MCP tools would need code in the head); `ToolError` for refusals (rejected: a refusal is a normal result whose
  message tells the LLM what to try instead, Principle II).

## R4. Agent speaks first, nudges, ending the call

- **Decision**: the generic session keeps its own opening timer and empty-turn nudge (framework-free asyncio,
  shared by both heads). `CallHooks.inject(text)` in the LiveKit head appends a developer message to the agent's
  chat context and calls `session.generate_reply()`, as Pipecat's `LLMRunFrame` does. `CallHooks.hangup()` sends the
  call result to the page, then `session.shutdown(drain=True)` (queued goodbye still plays), then
  `ctx.delete_room()`.
- **Evidence**: `generate_reply`/`say` `agent_session.py:1644-1760`; `shutdown(drain=True)` `:1331`;
  `JobContext.delete_room` `job.py:879-897`; `Agent.update_chat_ctx` `voice/agent.py:250`.
- **LiveKit alternative evaluated** (`user_away_timeout`, default 15 s, `agent_session.py:448`): it signals that the
  *caller* went quiet; our nudge answers an *empty LLM reply* (a Gemini quirk) and the opening encodes a call-flow
  rule (who opens, after how long). Rejected as the driver; disabled (`None`) so it does not fire beside ours.

## R5. Interruptions and "what the agent actually said"

- **Decision**: use LiveKit's interruption handling in `"vad"` mode with false-interruption resume, and take the
  agent's transcript line from LiveKit's assistant `ChatMessage` (already cut to what was played, with
  `interrupted=True`). Our per-sentence `agent_spoke()` call stays inside the spoken-text hook (it feeds business
  state: address/number given, price asks, goodbye detection).
- **Evidence**: `InterruptionOptions` `voice/turn.py:166-215`; `ChatMessage.interrupted` and `metrics`
  `llm/chat_context.py:410-415`. Adaptive mode runs on LiveKit Inference: 40,000 requests/month dev allowance for
  self-hosted agents, then falls back to VAD (`docs.livekit.io/deploy/admin/quotas-and-limits.md`, "Adaptive
  interruption handling"); off by default outside Cloud/dev (`voice/agent_activity.py:5869-5875`).
- **Alternatives**: adaptive mode (rejected as default: metered allowance, cloud round-trip; can be tried in
  Stage 3 as a setting); porting our Pipecat spoken-text tracking (rejected: LiveKit already truncates the message
  to the played audio, which is the weakness we patched by hand in Pipecat).

## R6. Turn detection vs our VAD stop time

- **Decision**: `inference.TurnDetector(version="v1-mini")` pinned, plus Silero VAD for segmentation and barge-in.
  Endpointing defaults (min 0.5 s, max 3.0 s) replace Pipecat's VAD `stop_secs`.
- **Evidence**: v1-mini "runs locally on CPU, free to use in any context"; in `dev` mode with Cloud credentials the
  default is the metered `v1` (`docs.livekit.io/agents/logic/turns/turn-detector.md`, model versions and default
  selection), hence pinning; source `inference/eot/detector.py:36-124` (~450 MB RSS noted at `:55`).
- **Alternatives**: full `v1` (metered allowance, 7,500 requests/month self-hosted); VAD-only (kept as the fallback
  setting `ORDER_AGENT_TURN=vad` if v1-mini misjudges Pakistani English in SC-003 runs).

## R7. Join pass (access token)

- **Decision**: `POST /api/livekit/join` in the existing web app (behind the same Caddy login) validates the call
  request, takes the call slot, creates room `call-<uuid>` (`empty_timeout=30`, `max_participants=2`), creates the
  agent dispatch, and returns `{url, token, room, call_id}`. Token: identity `caller-<uuid>`, grants
  `room_join` for that one room, `can_publish`, `can_subscribe`, `can_publish_data=False`, TTL 60 s.
- **Evidence**: `livekit-api: access_token.py:28` (default TTL 6 h, so it must be set), `:205` `with_ttl`,
  `:33-76` `VideoGrants`; `room_service.py:58` `create_room`, `agent_dispatch_service.py:39` `create_dispatch`;
  token guidance `docs.livekit.io/frontends/build/authentication.md`.
- **Reuse is refused because**: the TTL only allows joining within 60 s; the room is deleted at call end; a rejoin
  that re-creates the room gets no agent (explicit dispatch, R1); and the agent's call-start callback is refused for
  any call that is not the slot's current one (R9), so the job request is rejected.

## R8. Browser client

- **Decision**: vendor `livekit-client` 2.26.3 `dist/livekit-client.esm.mjs` (self-contained ES module, no imports,
  1.5 MB, Apache-2.0) as `heads/livekit/page/vendor/livekit-client.esm.mjs` with a LICENSES.txt, like today's
  Pipecat vendor files. The page: `new Room()`, `room.connect(url, token)`, publish the microphone with
  `echoCancellation`/`noiseSuppression` on, attach the agent's audio track, `room.registerTextStreamHandler(
  "lk.transcription", ...)` for both speakers' lines (all text via `textContent`), and
  `registerTextStreamHandler("order-agent.call_result", ...)` for the result card. Agent status from the
  `lk.agent.state` participant attribute.
- **Evidence**: transcripts on topic `lk.transcription` with `lk.transcribed_track_id`/`lk.transcription_final`
  attributes (`docs.livekit.io/agents/multimodality/text.md`; constants `livekit/agents/types.py:9-31,87-88`);
  agent-side `send_text(text, topic=...)` `livekit/rtc/participant.py:862`; client has `registerTextStreamHandler`.
- **Alternatives**: keep RTVI-style messages (rejected: LiveKit forwards transcriptions itself); CDN script
  (rejected: we vendor, as today).

## R9. Call start/end signalling to the web app (one-call slot)

- **Decision**: local HTTP callback. The agent posts `call-start` (on job request, before accepting) and `call-end`
  (from a shutdown callback, always) to `http://127.0.0.1:<port>/internal/livekit/...` with header
  `X-Order-Agent-Token` (`ORDER_AGENT_INTERNAL_TOKEN` in `.env`). The web app's reservation wraps the existing
  `CALL_SLOT`: taken when the pass is issued; freed on call-end, if call-start does not arrive within 20 s
  (the page's "agent did not join" time), or by the liveness checks (review 2026-12-11: the room checked every 60 s from 60 s after call-start, two empty
  answers in a row end the call; every call ends 30 min after call-start; ending deletes the room, then frees the
  slot). `CallSlot` itself is unchanged, so the
  Pipecat `/start` guard sees LiveKit calls as busy and vice versa (FR-008).
- **Rationale**: works the same against the local dev server and Cloud, offline, with no public endpoint. Decision 3
  of the spec already names a local callback.
- **Alternatives**: LiveKit webhooks (`room_finished`, `participant_left`) via `WebhookReceiver`
  (`livekit-api: webhook.py:8`) — rejected: Cloud must reach a public HTTPS route that bypasses the login, and the
  local dev server needs separate webhook config; polling `list_participants` (kept as the safety net's liveness check behind
  call-end).

## R10. Text-only mode and SC-001 on the new stack

- **Decision**: drive the restaurant job in an in-process `AgentSession(llm=...)` with no room, STT or TTS
  (LiveKit's unit-test mode), from a harness script `livekit_textsim.py` that `run_suite.py --stack livekit` starts
  once per attempt (fresh process, like today's bot). The harness plays the scenario's persona with the same
  instruction template (`pipecat.evals.persona`) and simulator config, writes `conversation.json` in Pipecat's format,
  judges it with `pipecat.evals.simulation_judge.EvalSimulationJudge(scenario).judge(messages)` (documented for
  saved conversations), and the existing `check_report_full` + `settle_*` code scores the report unchanged.
- **Evidence**: text-mode sessions without a room (`docs.livekit.io/testing/unit-tests.md`; `session.run`
  `agent_session.py:895-915`; `wait_for_idle` `:1969`); spike passed (R3). LiveKit Agent Simulations run only on
  LiveKit Cloud (`docs.livekit.io/testing/simulations.md`, prerequisites), so they are not used for scored runs.
- **Alternatives**: LiveKit Simulations (cloud-only, counts against quotas, different judge — breaks comparability);
  an RTVI bridge so Pipecat's `EvalSession` can talk to LiveKit (rejected: re-implements Pipecat's eval wire);
  LiveKit `RunResult.expect...judge()` (kept for small unit tests of the job on LiveKit, not for scoring).

## R11. Custom STT and TTS (local Whisper, Kokoro)

- **Decision (STT)**: `WhisperSTT(stt.STT)` with `STTCapabilities(streaming=False, interim_results=False)`,
  `_recognize_impl` runs faster-whisper (`small`, int8, CPU, hint prompt from the job) in a thread and drops hint
  echoes and Whisper phantoms (shared helpers). LiveKit wraps a non-streaming STT in `stt.StreamAdapter` with the
  session's VAD automatically.
- **Decision (TTS)**: `KokoroTTS(tts.TTS)` with `TTSCapabilities(streaming=False)`, sample rate 24 kHz;
  `ChunkedStream._run` calls `kokoro_onnx.Kokoro.create_stream` and pushes int16 PCM via `AudioEmitter`. Our
  clause-first split becomes a LiveKit `SentenceTokenizer` given to `tts.StreamAdapter`, so LiveKit schedules the
  pieces and the transcript still follows the LLM text.
- **Evidence**: `stt/stt.py:135-147,221-235`; automatic adapter `voice/agent.py:525-533`; `tts/tts.py:54,226,285,
  854-1030` (`AudioEmitter.initialize/push/flush`); TTS adapter with sentence tokenizer `voice/agent.py:624-633`,
  `tts/stream_adapter.py:26-40`. Kokoro is `kokoro-onnx` 0.6.1 and Whisper `faster-whisper` 1.2.1 (uv.lock), already
  installed; Pipecat's own Kokoro service uses `create_stream` the same way.
- **Alternatives**: LiveKit Inference STT/TTS (trial-sized credits, $2.50/month: not a default); streaming Whisper
  (no such local model on CPU).

## R12. Gemini through LiveKit's Google plugin

- **Decision**: `livekit.plugins.google.LLM(model=<pick_model result>, api_key=settings.google_api_key,
  http_options=<same retry options as llm_http_options()>)`. Model choice is `Settings.model`
  (`gemini-3.5-flash-lite`) with the same probe and fallback (`gemini-2.5-flash`) as the Pipecat head; the probe
  moves to a shared module (it imports only `google.genai`). The key is read from `GOOGLE_API_KEY` as today.
- **Evidence**: plugin constructor `livekit-plugins-google: llm.py:201-228` (`api_key` or `GOOGLE_API_KEY`,
  `http_options`). Groq/Ollama providers are not ported in this feature (Gemini is the agent's model; Groq is
  test-only by Saif's rule).

## R13. Local dev server and Cloud

- **Decision**: `livekit-server --dev` (Windows zip from GitHub releases v1.14.0) for offline tests: `ws://localhost:7880`,
  key `devkey`, secret `secret` (`docs.livekit.io/transport/self-hosting/local.md`). Cloud: the same three variables
  `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` in `.env`. Switching is a settings change (FR-007).
- **Free-tier fact that corrects the spec's assumption**: Cloud's 1,000 "agent session minutes" apply to agents
  *deployed to* LiveKit Cloud. Our agent is self-hosted, so it uses WebRTC participant minutes (5,000/month; agent +
  browser = 2 per call, about 2,500 call-minutes). The Build plan is a hard cap: requests fail at the limit instead of
  billing (`docs.livekit.io/deploy/admin/quotas-and-limits.md`, intro and "Metered resources").

## R14. Noise cancellation

- **Decision**: browser-side WebRTC `noiseSuppression` and `echoCancellation` only (free, client side).
- **Evidence**: LiveKit's enhanced models (Krisp, ai-coustics) need LiveKit Cloud transport and are priced
  (`docs.livekit.io/transport/media/noise-cancellation.md`); `livekit-plugins-noise-cancellation` is under LiveKit's
  terms of service, not an open licence. Rejected: not free beyond Cloud, absent on the local dev server.

## R15. Latency logging (SC-003) and metrics

- **Decision**: on each assistant `conversation_item_added`, log `Turn latency: {e2e_latency:.2f}s` (same line as
  `heads/voice/latency.py`, so `turn_latencies()` parses both stacks) and one `Turn latency part:` line with the
  user message's `end_of_turn_delay` and `transcription_delay` and the assistant's `llm_node_ttft` and
  `tts_node_ttfb`. Stage 3's `compare_stacks.py` reads both stacks' logs and reports median and worst per stage plus
  outcomes.
- **Evidence**: `MetricsReport` fields `llm/chat_context.py:280-345`; `e2e_latency = started_speaking_at -
  user stopped_speaking_at` (`voice/agent_activity.py:3863-3864`), the same interval as Pipecat's
  `UserBotLatencyObserver` (caller stops → agent speaks). `metrics_collected` events (`voice/events.py:310-326`) are
  logged at debug only.

## R16. Preemptive generation and speech scheduling vs our clause TTS and "Okay."

- **Decision**: turn on LiveKit preemptive LLM generation (free, local). Keep the clause-first split (measured
  4.1 s → 0.7 s first audio on our CPU, Kokoro has no streaming input) as a tokenizer inside LiveKit's adapter
  (R11). Keep the controller's "Okay." policy (it is a business choice: only after a price, fee or unavailable item,
  once per turn) and speak it with `session.say(text, add_to_chat_ctx=False)` from the first tool of a turn.
- **Evidence**: `PreemptiveGenerationOptions` `voice/turn.py:217-245`; `RunContext.with_filler` (`voice/events.py:
  119-160`) waits for an idle session around a slow step *inside* a tool, but our wait is the follow-up LLM
  request after the tool, so it does not fit.

## R17. Core split (Decision 2)

- **Generic call session (stays in `controller/`)**: `CallSession` (today's `CallController` minus restaurant
  code): channel open + opening timer, nudge tracker/scheduler, transcript, `perform()` → job dispatch with the
  reply → finish → hangup ordering, `finish/drop` writing the job's report once, goodbye-line end path
  (`end_after_line`), hooks attach. `ToolSpec`, `ToolOutcome` (gains an optional `end=(outcome, reason)`),
  `NudgeTracker/Scheduler`, and the generic speech filter (code-like text, phone-number spelling, once-only lines)
  stay. New `controller/job.py`: the `Job` protocol (data-model.md).
- **Restaurant job (`jobs/restaurant_order/`)**: `ToolDispatcher`, `TOOL_SPECS`, `PLAN_ORDER_SPEC`, prompt, the
  Acknowledger policy, goodbye lines and their end outcomes, FR-009 same-turn repeat guard, report building,
  `call_result_message`, Whisper hint, and `CallController` kept as a façade (`CallSession` + restaurant job) with
  the same public API, so tests change import paths only.
- **Pipecat rewiring, zero behaviour change**: `pipeline.py`, `tools.py`, `hooks.py`, `acknowledge.py`, `bridge.py`
  and `http_api/store.py` import from the new places; the frames, order of events and texts are identical. Head-
  neutral helpers (call slot, call-request time/brief helpers, hint-echo/phantom filters, clause split, Gemini probe)
  move to `heads/shared/` with re-exports from their old modules; the pure restaurant page data
  (`restaurant_for_page`) and request parsing (`menu_request`) move into `jobs/restaurant_order/`, because the job
  registry needs them and a job may not import a head (analysis C1). Gate: full unit suite, `replay_calls.py --base main` with no
  differences, one scored Pipecat run (15 scenarios) matching the last baseline.
- **Help line's price guard**: the job's `spoken_text(sentence) -> str` hook (run after the generic filter, per
  sentence, in both heads) drops a sentence stating an amount that is not a price or fee in that restaurant file, and
  logs it; the agent then has only lookup-tool results to quote.
- **FR-013 SIP**: a phone caller is a SIP participant in the room (`RoomOptions.participant_kinds` defaults include
  SIP); the entrypoint reads the job and call request from dispatch metadata, which a SIP dispatch rule can set. No
  job change. Outbound (agent calls a restaurant) would use `CreateSIPParticipant` from the web app instead of a join
  pass; a trunk provider may cost money (flag before use).
- **FR-013 MCP tools**: a job may build its `tool_specs()` from an MCP server's tool list and dispatch through an MCP
  client, with job-level validators before and after each call; both heads then get the tools unchanged. LiveKit's
  native `mcp_servers=` (`agent_session.py:466`) is rejected because it bypasses the job's code checks (Principle II).

---

## Open items

O5 (added by analysis G1): which free alternative TTS provider proves FR-006's voice swap; resolved in Stage 3
(tasks T095), recorded as R18.

| # | Item | Impact | Resolution path |
|---|------|--------|-----------------|
| O1 | Whether `session.say("Okay.")` from inside a tool plays before the follow-up reply or queues behind it | "Okay." could come late (presentation only; scored runs keep it off) | Stage 1 test with a scripted LLM; else `with_filler(delay=0)`, else ack off on LiveKit |
| O2 | Gemini 3.5 flash-lite tool calling through the LiveKit plugin (thought signatures, developer role) not yet run live | SC-001 risk | First Stage 1 text-mode scenario (`happy_path`) before the 15-scenario run; fallback model as today |
| O3 | v1-mini turn detector accuracy and CPU time on Pakistani English and the 4-vCPU x86 (AMD EPYC) server | SC-003 risk | Measured in Saif's live calls; `ORDER_AGENT_TURN=vad` fallback |
| O4 | Whether Cloud signup asks for a card | Saif's action; Build plan hard-caps usage, so no surprise bill | Saif signs up when Stage 1 offline tests pass; sets a usage alert if a card is asked |

**O1 outcome (2026-12-11, T039-T040): first choice kept.** `session.say("Okay.", add_to_chat_ctx=False)` from the first
tool call of a generation step plays before the follow-up reply, both when the follow-up LLM answer is late (0.3 s)
and when it is immediate (`tests/test_livekit_agent.py::test_okay_plays_before_follow_up_reply`, text-mode
`AgentSession` with a scripted LLM). Why it holds: `say()` queues its speech at normal priority while the step runs
(`livekit-agents: voice/agent_activity.py:1904`), and the reply to the tool results re-queues the same speech handle at
the same priority only after the tools finish (`voice/agent_activity.py:4628-4630`); the speech queue is ordered by
priority, then time (`voice/agent_activity.py:2209-2213`). The "Okay." is not in the chat context or the transcript,
and `ORDER_AGENT_ACK=off` disables it (the policy is not asked), as on the Pipecat head. `with_filler` was not needed.


**O2 outcome (2026-12-13):** resolved. `run_suite.py --stack livekit --only happy_path` (evals/results/20261213-161542) called add_item, set_fees, set_minimum_order and confirm_order through LiveKit's Google plugin with gemini-3.5-flash-lite and placed the order at the quoted total; no fallback model needed.
