---

description: "Task list for 011 LiveKit Voice Core with Pluggable Jobs"
---

# Tasks: LiveKit Voice Core with Pluggable Jobs

**Input**: Design documents from `specs/011-livekit-core/` (spec.md incl. "Decisions After Review", plan.md,
research.md, data-model.md, quickstart.md, contracts/) and `.specify/memory/constitution.md` v1.0.0.

**Tests**: REQUESTED. Constitution Principle III makes test-first mandatory: every implementation task is preceded by
its failing-test task (RED), then the smallest change that passes (GREEN). A move/refactor keeps the existing suite
green without weakening any test; an existing test may change only its import path, with the reason "module moved".

**Organization**: by the plan's shipping stages (spec Decision 5). Each stage ends in a checkpoint that ships as its
own PR.

| Stage | Phases | User story | PR |
|---|---|---|---|
| Stage 1 | 1 Setup, 2 Foundational (S1a core split, gate A; S1b shared helpers), 3 LiveKit head + restaurant job (S1c, gate B), 4 Deploy | US1 (P1) | PR 1 |
| Stage 2 | 5 Help-line job | US2 (P2) | PR 2 |
| Stage 3 | 6 Provider switching + stack comparison, 7 Polish | US3 (P3) | PR 3 |

## Format: `- [ ] T### [P?] [Story?] [SAIF|QUOTA?] Description with file path`

- **[P]**: can run in parallel with the other [P] tasks of the same group (disjoint files, no dependency on an
  incomplete task).
- **[US1] [US2] [US3]**: user story from spec.md. Setup, Foundational and Polish tasks have none.
- **[SAIF]**: needs Saif himself (an account, his voice on a live call, his OK for a public action, or a merge).
  Stop and ask; never do it on his behalf.
- **[QUOTA]**: spends live free-tier quota (Gemini, Groq). Run only when Saif has messaged in the session (no
  scheduled or queued runs), one attempt per scenario (`--attempts 1`), after every free offline check is green.
- Test tasks name the file and the test functions; the implementation task that follows makes exactly those pass.

## Execution rules for every task

1. **Every commit is green**: `uv run pytest -q` passes before and after each task (baseline recorded in T001; never
   fewer tests passing). One task pair (RED + GREEN) = one or two commits, message `test|feat|refactor: T### ...`,
   ending with the attribution line the session requires.
2. Stage 1a and 1b are moves: code is moved verbatim; refusal strings, report fields, tool descriptions, prompts and
   spoken lines stay byte-identical (contracts/job-interface.md "Guarantees to test" 1). Improve nothing en route.
3. No network or real API in unit tests: fake LLM streams, fake LiveKit API client, in-memory callbacks, fake clock.
   Live tests live under `tests/live/` and are skipped unless `RUN_LIVE=1` (existing `tests/live/conftest.py`).
4. Before every commit: `git diff --cached | grep -nE 'gsk_|AIza|org_[A-Za-z0-9]{16,}|LIVEKIT_API_SECRET=.|ORDER_AGENT_INTERNAL_TOKEN=.|[A-Za-z]:.Users|/c/Users'`
   prints nothing. Never open or print `.env`. Evidence (logs, results) is scrubbed of keys, account ids, room
   tokens and local paths before commit (constitution V).
5. Pushing the branch follows the standing rule (secrets scan first); opening a PR or merging is always [SAIF].
6. Deploy scripts live in `../oracle-tools/` (beside the repo on Saif's PC) and are edited there, never copied into or
   committed to the repo.
7. Constrained fields are implemented per [data-model.md](data-model.md); tasks cite `Entity.field` instead of
   restating the rule.

---

## Phase 1: Setup (Stage 1)

- [x] T001 Record the baseline (no file changes; numbers go into the Stage 1 PR description)
  - Verify: `git branch --show-current` is `feat/livekit-core`; `git status --short` clean; `uv run pytest -q` pass
    count (1,571 collected on 2026-12-10); `uv run python replay_calls.py --base main` prints `0 act differently`;
    the Pipecat scored baseline is `evals/results/20261210-143632` (12/15: 3 judge/simulator faults, bot right by
    hand in all 15). Stop and report if any differs.

- [x] T002 Write the characterization parity test `tests/test_jobs_parity.py` and its fixture
  `tests/data/parity/restaurant_job_snapshot.json`, generated from today's unchanged code
  - Test `test_restaurant_texts_byte_identical_to_snapshot`: for every brief in `briefs/` and both restaurant goals in
    `restaurants/` (menu mode), the system prompt, `TOOL_SPECS` and `PLAN_ORDER_SPEC` schemas, `OPENING_TEXT`,
    `NUDGE_TEXT`/`MENU_NUDGE_TEXT`, the four goodbye lines and `stt_hint()` equal the snapshot. It passes now
    (characterization of a refactor, Principle III) and must stay green through all of Stage 1; later tasks change
    only where it imports from (reason "module moved").

- [x] T003 Write failing layer-rule tests in `tests/test_architecture.py`
  - Tests: `test_checker_catches_forbidden_jobs_imports` (params: `import pipecat`, `import livekit`,
    `from order_agent.heads.voice import x`, `from order_agent.heads.shared import x`, `from order_agent.config import Settings`),
    `test_checker_accepts_clean_jobs_snippet`, `test_checker_catches_forbidden_shared_head_imports` (pipecat, livekit,
    fastapi, `order_agent.heads.voice`), `test_checker_catches_forbidden_livekit_head_imports` (pipecat, fastapi,
    starlette, `order_agent.heads.voice`, `order_agent.heads.http_api`, `order_agent.model.rules`),
    `test_controller_may_not_import_jobs`, `test_model_and_controller_ban_livekit`. Fail: layers unknown.

- [x] T004 Add the three layers to `tests/architecture.py` so T003 passes
  - `livekit` joins `_THIRD_PARTY_BANNED`; new layers `jobs` (third party `loguru`, `pydantic`; internal model,
    controller, jobs), `heads/shared` (third party `google`, `loguru`, `numpy`; internal model, controller, jobs,
    config, heads.shared), `heads/livekit` (third party `livekit`, `google`, `loguru`, `numpy`, `faster_whisper`,
    `kokoro_onnx`, `aiohttp`, `dotenv`; internal model, controller, jobs, config, heads.shared, heads.livekit; plus
    `_HEAD_NARROWING`); `order_agent.jobs` forbidden in model and controller; heads/voice and heads/http_api may
    import `order_agent.jobs` and `order_agent.heads.shared`. Real-tree checks run per directory that exists.
  - Verify: `uv run pytest tests/test_architecture.py -q`, then `uv run pytest -q`.

---

## Phase 2: Foundational (Stage 1, steps S1a and S1b): core split with zero behaviour change

**Purpose**: split today's `CallController` into the generic `CallSession` and the restaurant job, and move
head-neutral helpers to `heads/shared/`, before any LiveKit code. Blocks every later phase.

### S1a: job interface and restaurant job

- [x] T005 Write failing tests `tests/test_jobs_interface.py`
  - `test_job_protocol_declares_members` (every member of the data-model.md Job table),
    `test_opening_and_once_line_are_frozen`, `test_tool_outcome_end_defaults_to_none`,
    `test_tool_outcome_payload_unchanged_by_end`. Fail: `order_agent.controller.job` missing.

- [x] T006 Create `order_agent/controller/job.py` and extend `order_agent/controller/tools.py`
  - `Job` Protocol per data-model.md `Job.job_id`, `Job.role`, `Job.opening`, `Job.instructions`, `Job.tool_specs`,
    `Job.dispatch`, `Job.nudge_text`, `Job.heard`, `Job.said`, `Job.spoken_text`, `Job.once_lines`,
    `Job.acknowledgement`, `Job.after_acknowledgement`, `Job.stt_hint`, `Job.build_report`, `Job.dropped_reason`,
    `Job.unavailable_line`, `Job.result_message`; `Opening` per `Opening.wait_secs`, `Opening.text`; `OnceLine` per
    `OnceLine.text`, `OnceLine.on_said`; `ToolOutcome.end` per data-model.md `ToolOutcome.end` (default `None`).

- [x] T007 Write failing tests `tests/test_jobs_restaurant_package.py`
  - `test_restaurant_modules_live_in_jobs`: `order_agent.jobs.restaurant_order.dispatcher.ToolDispatcher`,
    `.toolspecs.TOOL_SPECS`, `.toolspecs.PLAN_ORDER_SPEC`, `.prompt.build_system_prompt`,
    `.acknowledge.Acknowledger`, `.acknowledge.worth_acknowledging` import.
  - `test_controller_keeps_only_generic_modules`: `order_agent.controller.toolspecs` has `ToolSpec` and no
    `TOOL_SPECS`; `order_agent.controller.tools` has `ToolOutcome` and no `ToolDispatcher`;
    `order_agent.controller.prompt` and `order_agent.controller.acknowledge` no longer exist.

- [x] T008 Move the restaurant tool layer into `order_agent/jobs/restaurant_order/` (verbatim, `git mv` where whole files move)
  - New `order_agent/jobs/__init__.py`, `order_agent/jobs/restaurant_order/{__init__,dispatcher,toolspecs,prompt,acknowledge}.py`;
    update imports in `order_agent/controller/session.py`, `order_agent/heads/voice/{pipeline,tools,acknowledge}.py`,
    `order_agent/heads/http_api/store.py`, `tests/test_jobs_parity.py` and the existing tests (import paths only,
    each listed for the PR with "module moved"). No re-export from `controller/` (it may not import `jobs`).

- [x] T009 Write failing tests `tests/test_jobs_restaurant_job.py`
  - `test_restaurant_job_role_and_opening` (`role == "calling"`, `Opening(3.0, OPENING_TEXT)`),
    `test_restaurant_job_texts_match_snapshot` (instructions, `tool_specs()` incl. menu-mode `plan_order`,
    `nudge_text()`, `once_lines()` texts, `stt_hint()` against the T002 snapshot),
    `test_dispatch_unknown_tool_is_refusal_not_raise` (job-interface guarantee 3),
    `test_dropped_reason_includes_confirmed_total`, `test_build_report_returns_call_report_shape`,
    `test_unavailable_line_is_fixed_text`.

- [x] T010 Create the restaurant job in `order_agent/jobs/restaurant_order/{job,lines,hint}.py`
  - `RestaurantOrderJob(brief, menu_names)` implementing data-model.md `Job.*` (as cited in T006); `lines.py` holds
    the goodbye lines and their end outcomes (moved from `controller/speech.py` and `controller/session.py`);
    `hint.py` holds `stt_hint` moved from `order_agent/heads/voice/fast_stt.py`, which re-exports it;
    `unavailable_line` is one new fixed line (used only by the LiveKit head's LLM-failure path).

- [x] T011 Write failing tests `tests/test_controller_call_session.py` (with an in-test `FakeJob`) and `tests/test_jobs_restaurant_facade.py`
  - Session: `test_opening_injects_job_opening_text_after_wait`, `test_no_opening_when_job_opening_is_none`
    (guarantee 2), `test_tool_end_sends_reply_then_report_then_hangup`, `test_report_written_once_under_concurrent_ends`,
    `test_once_line_end_path_ends_call`, `test_drop_writes_call_dropped_with_job_reason`,
    `test_nudge_uses_job_nudge_text`, `test_timers_cancelled_before_hangup`,
    `test_session_module_imports_no_restaurant_code` (ast: no `order_agent.model.rules`, `order_agent.model.brief`,
    `order_agent.jobs`).
  - Façade: `test_call_controller_public_api_unchanged` (attribute list of today's `CallController`: `session`,
    `brief`, `instructions`, `perform`, `restaurant_spoke`, `*_goodbye_said`, `llm_turn_started`,
    `function_calls_started`, `llm_turn_ended`, `channel_opened`, `attach_hooks`, `finish`, `drop`, `add_line`,
    `agent_spoke`, `acknowledgement`, `after_acknowledgement`, `tool_specs`, `nudge_text`, `opening_text`,
    `finished`), `test_call_controller_is_session_plus_restaurant_job`.

- [x] T012 Split `order_agent/controller/session.py` into `CallSession` and add the façade `order_agent/jobs/restaurant_order/call.py`
  - `CallSession` per data-model.md `CallSession.job`, `CallSession.transcript`, `CallSession.started_at`,
    `CallSession.report`, `CallSession.report_path`, `CallSession.finished` and its state transitions; it still calls
    `write_report` from `session.py` (existing monkeypatches keep working). The FR-009 same-turn repeat guard, goodbye
    paths and report building move into the job. `CallController = CallSession(RestaurantOrderJob(brief))` with
    today's public API. Update `order_agent/controller/__init__.py`, the heads and tests: import paths only.

- [x] T013 Write failing tests `tests/test_controller_speech_generic.py`
  - `test_controller_speech_has_no_goodbye_constants`, `test_once_lines_reported_once`,
    `test_ignored_once_line_may_be_said_again` (guarantee 4), `test_job_spoken_text_empty_drops_sentence`
    (guarantee 5), `test_filter_order_is_code_phone_job_rewrite_oncelines`.

- [x] T014 Make `order_agent/controller/speech.py` generic
  - `SpokenTextGuard(once_lines, spoken_text=None, on_spoken=None, rewrite=None)` keeps today's matching (sentence
    sets, ignored line may repeat) over `Job.once_lines` (data-model.md `OnceLine.on_said`); `order_agent/heads/voice/pipeline.py`
    builds it from the restaurant job. Existing speech tests change import paths only.
  - The Pipecat pipeline keeps the old keyword API through the subclass in `jobs/restaurant_order/lines.py` (four source-text tests pin it).

- [x] T015 Gate A, unit suite: `uv run pytest -q` all green, count = T001 baseline + new tests
  - `git diff main --stat -- tests/` shows only new files and import-path edits; list each changed existing test file
    with "module moved" for the PR. `tests/test_jobs_parity.py` green.

- [x] T016 Gate A, offline replay: `uv run python replay_calls.py --base main` prints `0 act differently` and
  `0 on one side only` for every saved call under `evals/results/`.

- [x] T017 [QUOTA] Gate A, scored run on the Pipecat stack: `uv run python run_suite.py --attempts 1` (15 scenarios)
  - Done: scored run 20261211-041537: 12/15, all 15 right by hand (1 simulator fault, 2 judge faults; same as pre-split).
  - Same results by hand as the baseline `evals/results/20261210-143632`; simulator/quota faults labelled as today
    (constitution IV). Commit the scrubbed results directory `evals/results/<run>/`. Any bot-caused difference stops
    Stage 1 (systematic debugging, offline first).

### S1b: head-neutral helpers to `heads/shared/` (still zero change)

- [x] T018 Write failing tests `tests/test_heads_shared.py`
  - `test_shared_helpers_live_in_shared` (`heads.shared.call_slot.{CALL_SLOT,CallSlot,run_in_slot}`,
    `call_request.{karachi_now,brief_for_call,settings_brief}`, `hearing.{echoes_hint,is_whisper_phantom,speech_text}`,
    `clauses.split_clauses`, `gemini_probe.make_probe`),
    `test_restaurant_page_and_request_live_in_job` (`order_agent.jobs.restaurant_order.page.restaurant_for_page`,
    `order_agent.jobs.restaurant_order.request.menu_request`; the old paths `heads.voice.page_routes.restaurant_for_page`,
    `heads.voice.call_request.menu_request` and `heads.shared.call_request.menu_request` give the same objects),
    `test_old_voice_paths_reexport_same_objects` (identity, e.g. `heads.voice.call_slot.CALL_SLOT is heads.shared.call_slot.CALL_SLOT`),
    `test_shared_imports_no_voice_framework` (subprocess `python -I`: importing every `heads.shared` module leaves
    `pipecat`, `livekit`, `fastapi` out of `sys.modules`).

- [x] T019 Move the helpers into `order_agent/heads/shared/{__init__,call_slot,call_request,hearing,clauses,gemini_probe}.py`
  and the pure restaurant parts into `order_agent/jobs/restaurant_order/{page,request}.py`
  - Verbatim moves from `order_agent/heads/voice/{call_slot,call_request,fast_stt,clause_tts,probe}.py`, which keep
    re-exports. `restaurant_for_page` (from `page_routes.py`) and `menu_request` (from `call_request.py`) import only
    the Model, so they move into the restaurant job, and the heads re-export them (heads → jobs is allowed; a job may
    never import a head, constitution I, analysis C1). The Pipecat head and `/api/restaurants` are unchanged.

- [x] T020 Gate S1b: `uv run pytest -q` green and `uv run python replay_calls.py --base main` prints `0 act differently`
  (moves only; no scored run needed). **Checkpoint**: the core split is done and proven unchanged.

---

## Phase 3: User Story 1 - Order from a restaurant on the new stack (Priority: P1) (Stage 1, step S1c)

**Goal**: the restaurant job runs on a LiveKit head and a new `/livekit` page with today's behaviour.

**Independent test**: gate B in quickstart.md: the LiveKit unit tests, the dev-server smoke tests, the text-mode
scored suite (SC-001) and Saif's four scripted live calls (SC-002).

### Dependencies, config and shared job parts

- [x] T021 [US1] Write failing tests `tests/test_dependencies.py`
  - `test_pipecat_pin_unchanged` (`pipecat-ai==1.17.0` in `pyproject.toml`), `test_livekit_packages_pinned`
    (`livekit-agents[google,silero]==1.9.1`, `livekit-api==2.0.1`).

- [x] T022 [US1] Add the LiveKit dependencies to `pyproject.toml` and `uv.lock`
  - `uv add "livekit-agents[google,silero]==1.9.1" "livekit-api==2.0.1"` (research R0/dependency check). Then
    resolve for the Oracle trial server, which is x86_64 (AMD EPYC, VM.Standard.E5.Flex), not ARM:
    `uv pip compile pyproject.toml --python-version 3.12 --python-platform x86_64-manylinux_2_28` and for
    `x86_64-pc-windows-msvc`; both resolve with wheels for `livekit`, `livekit-blingfire` and the local turn-detector
    runtime. `uv run pytest -q` green, incl. `tests/test_http_import_budget.py` (the HTTP head must not pull LiveKit).

- [x] T023 [P] [US1] Write failing test `tests/test_livekit_page.py::test_vendor_module_present_and_licensed`
  - `order_agent/heads/livekit/page/vendor/livekit-client.esm.mjs` exists, has no remote imports; `LICENSES.txt` names
    livekit-client 2.26.3 and Apache-2.0.

- [x] T024 [P] [US1] Vendor `livekit-client` 2.26.3 `dist/livekit-client.esm.mjs` into
  `order_agent/heads/livekit/page/vendor/livekit-client.esm.mjs` with `order_agent/heads/livekit/page/vendor/LICENSES.txt` (research R8).

- [x] T025 [P] [US1] Write failing tests in `tests/test_config.py`
  - `test_livekit_settings_read_from_env` (monkeypatched env: `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`),
    `test_livekit_unconfigured_when_vars_missing`, `test_internal_token_and_web_url_defaults`
    (`ORDER_AGENT_INTERNAL_TOKEN`; `ORDER_AGENT_WEB_URL` default `http://127.0.0.1:7860`),
    `test_turn_setting_defaults_to_v1_mini_and_accepts_vad` (`ORDER_AGENT_TURN`, open item O3's fallback, pulled
    forward from Stage 3 so O3 can be acted on in Stage 1), `test_settings_repr_hides_livekit_secret_and_token`.

- [x] T026 [P] [US1] Add the LiveKit, callback and turn settings to `order_agent/config.py` (FR-007: hosted vs local
  dev server is only `LIVEKIT_URL`/key/secret).

- [x] T027 [US1] Write failing tests `tests/test_jobs_restaurant_result.py`
  - `test_result_message_matches_page_agent_contract` (keys `type`, `job_id`, `outcome`, `title`, `reason`, `lines`,
    `summary`; every amount a `str`; contracts/page-agent-messages.md), `test_not_ordered_and_dropped_cards`,
    `test_pipecat_call_result_message_unchanged` (characterization of `heads/voice/hooks.call_result_message`).

- [x] T028 [US1] Implement `order_agent/jobs/restaurant_order/result.py` and `RestaurantOrderJob.result_message`
  per data-model.md `Job.result_message`; the Pipecat card stays as it is.

- [x] T029 [US1] Write failing tests `tests/test_jobs_registry.py`
  - `test_registry_lists_restaurant_order`, `test_restaurant_page_data_matches_contract` (contracts/page-data.md:
    `choices` equal today's `restaurant_for_page()` output, `fields` limits equal `GoalInput`, `defaults` per
    restaurant, amounts as strings), `test_parse_request_returns_call_request`,
    `test_parse_request_errors_are_plain_value_errors` (unknown job, unknown choice, invalid fields, deliver-by too
    soon), `test_create_builds_restaurant_job_for_request`.

- [x] T030 [US1] Implement `order_agent/jobs/registry.py`
  - `JobDescriptor` per data-model.md `JobDescriptor.job_id`, `JobDescriptor.title`, `JobDescriptor.page_data`,
    `JobDescriptor.parse_request`, `JobDescriptor.create`; `CallRequest` per `CallRequest.job_id`,
    `CallRequest.choice_id`, `CallRequest.fields`. The restaurant entry builds page data with
    `jobs/restaurant_order/page.restaurant_for_page` and parses with `jobs/restaurant_order/request.menu_request`
    (moved in T019; never from `heads/`, constitution I, analysis C1).

### LiveKit head: tools, speech, agent

- [x] T031 [P] [US1] Write failing tests `tests/test_livekit_tools.py`
  - `test_toolspec_becomes_raw_schema_tool`, `test_outcome_becomes_tool_result_with_reply_required`,
    `test_successful_end_call_sets_reply_required_false`, `test_refusal_is_a_normal_result_not_tool_error`
    (Principle II), `test_tool_specs_reread_after_round_and_update_tools_called` (`plan_order` appears).

- [x] T032 [P] [US1] Implement `order_agent/heads/livekit/__init__.py` and `order_agent/heads/livekit/tools.py`
  (contracts/job-interface.md "Tool binding"; research R3).

- [x] T033 [P] [US1] Write failing tests `tests/test_livekit_local_stt.py` (fake faster-whisper model)
  - `test_capabilities_non_streaming`, `test_drops_hint_echo_and_whisper_phantom` (FR-012),
    `test_uses_job_stt_hint_as_prompt`, `test_model_loaded_once_per_process`.

- [x] T034 [P] [US1] Implement `order_agent/heads/livekit/local_stt.py` (`WhisperSTT`, research R11) using
  `heads/shared/hearing.py`.

- [x] T035 [P] [US1] Write failing tests `tests/test_livekit_local_tts.py` (fake Kokoro stream)
  - `test_capabilities_24k_non_streaming`, `test_pushes_int16_pcm_from_kokoro_stream`,
    `test_clause_tokenizer_matches_split_clauses`.

- [x] T036 [P] [US1] Implement `order_agent/heads/livekit/local_tts.py` (`KokoroTTS` + clause tokenizer for
  `tts.StreamAdapter`, research R11/R16) using `heads/shared/clauses.py`.

- [x] T037 [US1] Write failing tests `tests/test_livekit_agent.py` (text-mode `AgentSession`, scripted fake LLM)
  - `test_llm_node_filters_each_sentence` (code-like dropped, phone digits spelled, once-lines once),
    `test_dropped_sentence_not_spoken_not_in_transcript_not_in_context` (guarantee 5),
    `test_tool_call_chunks_pass_through_unchanged`, `test_once_line_end_ends_call`,
    `test_gemini_thought_signature_chunks_pass_through` (offline half of open item O2: a recorded-shape chunk with
    thought signatures and a developer-role message survives the wrapper), `test_agent_spoke_called_per_sentence`.

- [x] T038 [US1] Implement `order_agent/heads/livekit/agent.py` (`JobAgent`: instructions, runtime tools,
  `llm_node` spoken-text wrapper; plan "Key design points").

- [x] T039 [US1] Write failing tests for open item O1 in `tests/test_livekit_agent.py`
  - `test_okay_plays_before_follow_up_reply` (scripted LLM whose follow-up after a price tool is delayed; the speech
    order is "Okay." then the reply), `test_okay_not_added_to_chat_ctx`, `test_ack_off_setting_disables_okay`.

- [x] T040 [US1] Implement the "Okay." acknowledgement on LiveKit in `order_agent/heads/livekit/agent.py`
  - First choice: `session.say(text, add_to_chat_ctx=False)` from the first tool of a turn, policy from
    `Job.acknowledgement` (data-model.md). Fallback 1 if T039's order test fails: `RunContext.with_filler(delay=0)`.
    Fallback 2: acknowledgement off on LiveKit (`ORDER_AGENT_ACK=off` default for this head; scored runs keep it off
    anyway). Record the outcome in `specs/011-livekit-core/research.md` O1.

- [x] T041 [US1] Write failing tests `tests/test_livekit_bridge.py` and `tests/test_livekit_hooks.py`
  - Bridge: `test_events_map_to_call_session` (one case per row of the contracts/job-interface.md table),
    `test_tool_only_step_then_empty_followup_is_nudged`, `test_interrupted_reply_recorded_as_played`
    (barge-in edge case: LiveKit's truncated assistant message, `interrupted=True`),
    `test_unrecoverable_llm_error_says_unavailable_line_then_drops` (edge case: LLM free-tier limit),
    `test_silent_caller_gets_opening_and_nudges` (edge case).
  - Hooks: `test_inject_appends_developer_message_and_generates_reply`,
    `test_hangup_sends_result_then_drains_then_deletes_room` (order; each step attempted even if one fails).

- [x] T042 [US1] Implement `order_agent/heads/livekit/bridge.py` and `order_agent/heads/livekit/hooks.py`
  (pure event translation, no conversation state; research R4/R5).

- [x] T043 [US1] Write failing tests `tests/test_livekit_session_factory.py`
  - `test_default_session_options` (v1-mini turn detector, `vad` interruption with false-interruption resume,
    preemptive generation on, `max_tool_steps=10`, `user_away_timeout=None`, `close_on_disconnect=True`; research R2),
    `test_turn_setting_vad_uses_vad_endpointing` (O3 fallback), `test_gemini_llm_uses_pick_model_and_retry_options`,
    `test_whisper_and_kokoro_by_default` (FR-006).

- [x] T044 [US1] Implement `order_agent/heads/livekit/session_factory.py` (AgentSession from Settings; research R2,
  R6, R12; Gemini probe from `heads/shared/gemini_probe.py`).

- [x] T045 [P] [US1] Write failing tests `tests/test_livekit_latency.py`
  - `test_turn_latency_line_parsed_by_turn_latencies` (same `Turn latency: {e2e:.2f}s` format as
    `heads/voice/latency.py`), `test_part_line_has_four_stages` (EOU, STT, LLM TTFT, TTS TTFB; FR-009).

- [x] T046 [P] [US1] Implement `order_agent/heads/livekit/latency.py` (research R15).

### LiveKit head: web app parts, callbacks, server, page

- [x] T047 [P] [US1] Write failing tests (client side) in `tests/test_callbacks.py`
  - `test_call_start_accepts_on_200`, `test_call_start_rejects_on_409_or_unreachable_or_5xx`,
    `test_call_end_retries_three_times_then_gives_up`, `test_token_header_sent`, `test_timeout_is_3s`
    (contracts/agent-callbacks.md; in-memory HTTP fake).

- [x] T048 [P] [US1] Implement `order_agent/heads/livekit/callbacks.py`.

- [x] T049 [US1] Write failing tests `tests/test_join_pass.py` (fake LiveKit API, fake clock)
  - `test_join_returns_pass_and_creates_room_then_dispatch` (side-effect order of contracts/join-pass.md),
    `test_token_grants_one_room_ttl_60_and_no_data_publish` (decode with a test secret),
    `test_busy_when_pipecat_call_active` and `test_pipecat_start_busy_when_livekit_reserved` (FR-008, one shared
    `CALL_SLOT`), `test_bad_request_messages`, `test_body_over_16k_is_413`,
    `test_unconfigured_unreachable_or_quota_refused_is_503_and_releases_slot` (edge cases: media service down, free
    minutes used up), `test_reservation_expires_after_20s_and_deletes_room`, `test_15min_cap_checks_participants`,
    `test_dispatch_metadata_carries_call_request` (FR-013 SIP path).

- [x] T050 [US1] Implement the join pass and reservation in `order_agent/heads/livekit/web.py`
  - `JoinPass` per data-model.md `JoinPass.url`, `JoinPass.token`, `JoinPass.room`, `JoinPass.call_id`;
    `CallReservation` per `CallReservation.call_id`, `CallReservation.room`, `CallReservation.job_id`,
    `CallReservation.state`, `CallReservation.reserved_at`, `CallReservation.started_at`; plain ASGI, imports only
    `livekit.api` (FR-010).

- [x] T051 [US1] Write failing tests (server side) in `tests/test_callbacks.py`, `tests/test_livekit_web.py` and `tests/test_bot_entry.py`
  - `test_internal_call_start_matches_reservation`, `test_call_start_for_other_or_expired_call_is_409` (join pass
    reuse refused), `test_call_end_is_idempotent_and_releases_slot`, `test_wrong_token_is_403`,
    `test_forwarded_request_is_403`; `test_jobs_api_matches_page_data_contract`,
    `test_livekit_page_served_with_no_cache`, `test_web_module_imports_only_livekit_api`;
    `tests/test_bot_entry.py::test_livekit_routes_registered` (`/livekit`, `/api/livekit/jobs`,
    `/api/livekit/join`, `/internal/livekit/*`) and `test_pipecat_routes_unchanged` (FR-001).

- [x] T052 [US1] Implement the internal callbacks, `/livekit` page route and `/api/livekit/jobs` in
  `order_agent/heads/livekit/web.py`, and register them on the runner app in `bot.py`.

- [x] T053 [US1] Write failing tests `tests/test_livekit_server.py`
  - `test_on_request_posts_call_start_then_accepts`, `test_on_request_rejects_when_not_current`,
    `test_entrypoint_reads_job_and_request_from_dispatch_metadata` (FR-013: a SIP dispatch rule could set the same
    metadata), `test_shutdown_callback_posts_call_end_with_report_file_name`,
    `test_caller_disconnect_writes_call_dropped` (edge case), `test_server_options` (`agent_name="order-agent"`,
    `num_idle_processes=1`, `setup_fnc` preloads Whisper, Kokoro, VAD and the turn detector once).

- [x] T054 [US1] Implement `order_agent/heads/livekit/server.py` and `order_agent/heads/livekit/__main__.py`
  (research R1; `python -m order_agent.heads.livekit dev|start|download-files`).

- [x] T055 [US1] Write failing static tests in `tests/test_livekit_page.py`
  - `test_page_writes_text_with_textcontent_only` (no `innerHTML`), `test_page_registers_transcription_and_call_result_handlers`,
    `test_page_timeouts_30s_connect_20s_agent_join`, `test_page_renders_jobs_generically` (no job id hard-coded),
    `test_microphone_constraints` (echo cancellation, noise suppression, auto gain; research R14),
    `test_busy_and_error_messages_come_from_server`.

- [x] T056 [US1] Implement the page `order_agent/heads/livekit/page/{index.html,app.js,style.css}`
  (contracts/page-agent-messages.md, contracts/page-data.md).

### Text mode for SC-001

- [x] T057 [US1] Write failing tests `tests/test_livekit_textmode.py` and in `tests/test_suite.py`
  - `test_text_session_runs_restaurant_job_with_fake_llm_and_writes_report`,
    `test_conversation_json_matches_pipecat_format`; `tests/test_suite.py::test_stack_livekit_runs_textsim_once_per_attempt`,
    `test_livekit_results_scored_by_check_report_full`.

- [x] T058 [US1] Implement `order_agent/heads/livekit/textmode.py`, the harness `livekit_textsim.py` and
  `run_suite.py --stack livekit` (research R10; persona, simulator config and `EvalSimulationJudge` reused).

### Gate B

- [x] T059 [US1] Gate B, unit: `uv run pytest -q` all green (no network); `uv run python replay_calls.py --base main`
  still `0 act differently` (Pipecat path untouched).

- [x] T060 [US1] Write the dev-server smoke tests `tests/live/test_livekit_devserver.py` (skipped unless `RUN_LIVE=1`;
  a `livekit.rtc` participant, no browser)
  - `test_agent_joins_and_opens_call`, `test_caller_audio_is_transcribed` (publishes a restaurant line synthesised
    by Kokoro at test start, no committed audio), `test_disconnect_writes_call_dropped_and_frees_slot`,
    `test_second_join_is_busy`, `test_agent_down_frees_slot_after_20s`, `test_reused_pass_after_call_gets_no_agent`.

- [ ] T061 [US1] [QUOTA] Gate B, offline end-to-end on the local dev server (a few Gemini requests)
  - Start `livekit-server.exe --dev` (v1.14.0 Windows zip, kept outside the repo), `uv run python bot.py`,
    `uv run python -m order_agent.heads.livekit dev`; `RUN_LIVE=1 uv run pytest tests/live/test_livekit_devserver.py -q`
    all pass; open `http://localhost:7860/livekit` and confirm the page loads, joins and plays the opening line.

- [x] T062 [US1] [QUOTA] Open item O2: one text-mode scenario first (2026-12-13, evals/results/20261213-161542: tool calling works through the LiveKit Google plugin; ordered at the quoted 2100; scored restaurant_error because the simulator said no delivery fee against its menu's 150):
  `uv run python run_suite.py --stack livekit --only happy_path --attempts 1`
  - Pass → T063. Fail on tool calling (thought signatures, developer role): switch to the fallback model
    `gemini-2.5-flash` through the existing `pick_model` probe/fallback and rerun once; if that fails too, stop
    spending quota, reproduce offline by extending `test_gemini_thought_signature_chunks_pass_through` with the saved
    request shape, fix, then rerun. Record the outcome in `specs/011-livekit-core/research.md` O2.

- [x] T062a [US1] (batch 7 review) A bot-side Gemini 429/503 on `--stack livekit` is `quota_error`, as on Pipecat:
  `order_agent/evaltools/suite.py` `bot_log_quota_errors` also reads the LiveKit bridge's "The LLM failed for good"
  error line; Pipecat scoring unchanged (its bot never logs that line). Tests in `tests/test_suite.py`
  (`test_bot_log_quota_errors_reads_the_livekit_heads_llm_failure`, `test_livekit_bot_429_on_a_dropped_call_is_quota_error`).

- [ ] T063 [US1] [QUOTA] SC-001: `uv run python run_suite.py --stack livekit --attempts 1` (all 15)
  - `evals/results/<run>/summary.md` has the Pipecat columns; every scenario right by hand, with the same results as
    T017; simulator/quota faults labelled. Commit the scrubbed results.

- [ ] T064 [US1] [SAIF] Open item O4: Saif creates the LiveKit Cloud Build plan project (only after T061 passes on the
  local dev server, before any live call or deploy); if signup asks for a card he sets a usage alert; he puts
  `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` into `.env` himself. No paid add-on is enabled (FR-014).

- [ ] T065 [US1] [QUOTA] SC-005 (media): switch `.env` from dev-server to Cloud values (Saif edits), restart both
  processes, run `RUN_LIVE=1 uv run pytest tests/live/test_livekit_devserver.py -q` against Cloud; switch back to the
  dev server and rerun one test. Only a settings change and a restart are needed.

- [ ] T066 [US1] [SAIF] SC-002 and SC-003 data: Saif's four scripted live calls on `/livekit` (Cloud) and the same
  four on the Pipecat page `/`
  - Calls: Crumble in plurals; Bundu Khan with names only and a dish running out; an edited goal (avoid chicken,
    budget 1500); the default goal. Pass per LiveKit call: correct confirmed total, order stated once per plan, no
    avoided dish, transcript bubbles and result card. Save both stacks' bot logs and reports, scrubbed, under
    `evals/results/live-<date>/` for T101. Note any turn cut-off or late reply for O3.

- [ ] T067 [US1] Open item O3 (accuracy on the PC): from the T066 logs, count turns where the agent replied while
  Saif was mid-sentence and read the `Turn latency part:` EOU values
  - If cut-offs happen in two or more calls, or the median EOU wait exceeds Pipecat's VAD stop time by more than
    0.3 s, set `ORDER_AGENT_TURN=vad` as the LiveKit default in `order_agent/config.py` (test-first in
    `tests/test_config.py`) and [SAIF] repeat one call. Record the result in `specs/011-livekit-core/research.md` O3.

**Checkpoint (S1c)**: the restaurant job runs on LiveKit; SC-001 and SC-002 have evidence.

---

## Phase 4: User Story 1 - Deploy (Stage 1, SC-006)

**Goal**: the new page runs on the Oracle trial server (x86_64, AMD EPYC, VM.Standard.E5.Flex, 4 vCPU, 16 GB)
behind the same login. Scripts stay in `../oracle-tools/` beside the repo (never committed).

- [x] T068 [US1] Edit `../oracle-tools/setup.sh` locally (outside the repo)
  - Fix the header comment (it says Ampere A1/ARM; the server is x86_64 AMD EPYC, VM.Standard.E5.Flex);
    check that `.env` has `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` and generate
    `ORDER_AGENT_INTERNAL_TOKEN` if missing (never echo values); add a second systemd unit `order-agent-livekit.service`
    (`ExecStart=$UV run --frozen --no-dev python -m order_agent.heads.livekit start`, `After=order-agent.service`,
    `Restart=on-failure`); pre-download the turn-detector weights with `python -m order_agent.heads.livekit download-files`;
    Caddy unchanged (`/livekit` and `/api/livekit/*` sit behind the existing login; `/internal/livekit/*` refuses
    proxied requests, contracts/agent-callbacks.md).

- [x] T069 [US1] Update `../oracle-tools/deployment.md` (x86 trial server instead of Ampere
  A1; the second service; the LiveKit variables by name only) and verify: `bash -n setup.sh` passes; no secret value in
  either file; `git status --short` in the repo shows nothing from `oracle-tools/`.

- [ ] T070 [US1] [SAIF] Deploy with Saif's OK: he copies `setup.sh` to the server, runs
  `BRANCH=feat/livekit-core bash ~/setup.sh`, fills the server's `.env` LiveKit values himself;
  `systemctl status order-agent order-agent-livekit` shows both active.

- [ ] T071 [US1] [SAIF] Open item O3 (server CPU): one call on `https://<server>/livekit`; read the agent's
  `Turn latency part:` EOU values and the agent process CPU during the call (`top -b -n 5 -p <pid>`). If CPU
  saturates or EOU is more than 0.3 s above the PC's T066 median, set `ORDER_AGENT_TURN=vad` in the server's `.env`,
  restart `order-agent-livekit`, recheck. Record in `specs/011-livekit-core/research.md` O3.

- [ ] T072 [US1] [SAIF] SC-006: Awais opens `https://<server>/livekit`, logs in, finishes a restaurant call without
  help; Saif reports the result.

- [ ] T073 [US1] Stage 1 review: independent review (spec compliance, then code quality) of `git diff main...HEAD`;
  secrets grep of the whole diff; the PR description lists changed tests with reasons, gate A (T015-T017), gate B
  (T059-T063) and SC-002/SC-005/SC-006 evidence (T065, T066, T072).

- [ ] T074 [US1] [SAIF] Open the Stage 1 PR and merge it, each only with Saif's explicit OK.

**Checkpoint (Stage 1 / PR 1)**: US1 done and deployed; FR-001, FR-002, FR-005 to FR-008, FR-010 to FR-012 met.

---

## Phase 5: User Story 2 - Add a new job without touching the core (Priority: P2) (Stage 2)

**Goal**: the restaurant help line (answering role) added as a new job only.

**Independent test**: help-line text-mode and live checks pass; the Stage 2 diff touches no core, head or page file
(SC-004).

- [ ] T075a [US2] Write failing tests that `CallSession.finish()` writes a report for a non-restaurant job
  - A `FakeJob` whose report type is not `CallReport` gets its report written through a job-supplied summary
    (`tests/test_controller_session_generic_report.py`).

- [ ] T075b [US2] Implement it in `order_agent/controller/session.py` and `jobs/base.py`
  - Add a `Job.summary(report) -> str` member (default delegates to today's restaurant summary for restaurant jobs) or
    route `write_report` through the job. Keep the `write_report` call inside `controller/session.py` so existing
    monkeypatches still work. Zero behaviour change for the restaurant job (parity snapshot unchanged).

- [ ] T075 [P] [US2] Write failing tests `tests/test_menu_lookup.py`
  - `test_lookup_exact_dish_returns_file_price` (malai boti → Decimal from `restaurants/bundu_khan.yaml`),
    `test_lookup_uses_matching_normalise_for_names`, `test_lookup_missing_dish_not_found_and_no_price`,
    `test_lookup_section_lists_items` ("What BBQ do you have?"), `test_file_amounts_include_fee_and_minimum`.

- [ ] T076 [P] [US2] Implement `order_agent/model/menu_lookup.py` (pure; results per data-model.md `Lookup.query`,
  `Lookup.found`, `Lookup.item`, `Lookup.price_pkr`).

- [ ] T077 [US2] Write failing tests `tests/test_help_line_tools.py`
  - `test_lookup_menu_spec_schema`, `test_dispatch_lookup_records_lookup`, `test_dispatch_unknown_tool_is_refusal`,
    `test_dispatch_never_raises_on_bad_args`, `test_end_call_after_goodbye_sets_end_answered`.

- [ ] T078 [US2] Implement `order_agent/jobs/help_line/{__init__,tools}.py` (`lookup_menu` and `end_call` specs and
  dispatch; `ToolOutcome.end` per data-model.md `ToolOutcome.end` with outcome `answered`; `Lookup.at` set per lookup).
  FR-004 as clarified (analysis I2): the caller ends the call by saying goodbye, then the agent says one closing line
  and calls `end_call` (outcome `answered`); a caller who hangs up first gives `call_dropped` with the lookups kept.

- [ ] T079 [US2] Write failing tests `tests/test_help_line_guard.py`
  - `test_sentence_with_file_price_kept`, `test_sentence_with_unknown_amount_dropped_and_logged`,
    `test_fee_and_minimum_amounts_kept`, `test_sentence_without_amount_kept`, `test_spoken_number_words_checked`
    ("nine hundred rupees" via `model/spoken_numbers.py`).

- [ ] T080 [US2] Implement `order_agent/jobs/help_line/guard.py` (the job's `spoken_text` hook, spec Decision 4).

- [ ] T081 [US2] Write failing tests `tests/test_help_line_job.py`
  - `test_role_answering_and_no_opening`, `test_instructions_ground_answers_in_lookups`, `test_report_shape`,
    `test_dropped_report_keeps_lookups`, `test_result_message_lists_lookups_in_contract_shape`,
    `test_registry_lists_help_line_with_empty_fields_and_menu_choices`, `test_help_line_imports_no_framework`.

- [ ] T082 [US2] Implement `order_agent/jobs/help_line/{job,report}.py` and the registry entry in `order_agent/jobs/registry.py`
  - `HelpLineJob` per data-model.md `Job.role` (`answering`), `Job.opening` (`None`), `Job.spoken_text`;
    `HelpLineReport` per `HelpLineReport.outcome`, `HelpLineReport.reason`, `HelpLineReport.restaurant_id`,
    `HelpLineReport.lookups`, `HelpLineReport.blocked_sentences`, `HelpLineReport.transcript`,
    `HelpLineReport.started_at`, `HelpLineReport.ended_at`.

- [ ] T083 [US2] Write tests `tests/test_help_line_livekit.py` (text-mode session, scripted fake LLM, existing head
  only)
  - `test_caller_speaks_first_and_agent_waits`, `test_price_answer_comes_from_lookup_tool`,
    `test_unknown_dish_is_not_on_menu_without_price`, `test_goodbye_ends_call_and_report_lists_three_lookups`,
    `test_invented_price_sentence_blocked_and_not_spoken`. Expected green with no head change; a failure that needs a
    head change is a Stage 1 defect: fix it in its own commit and say plainly in the PR that SC-004 then needed a fix.

- [ ] T084 [US2] Write failing test `tests/test_livekit_textmode.py::test_scripted_caller_lines_mode` (the harness
  plays fixed caller lines for a chosen job and choice, then writes the job's report).

- [ ] T085 [US2] Add `--job`, `--choice` and `--caller-lines` to the harness `livekit_textsim.py` (harness, not core)
  so the T084 test passes.

- [ ] T086 [US2] SC-004 diff check: `git diff <Stage 1 merge>..HEAD --stat -- order_agent/controller order_agent/heads`
  is empty; the diff has only `order_agent/jobs/help_line/`, `order_agent/model/menu_lookup.py`,
  `order_agent/jobs/registry.py`, `livekit_textsim.py` and tests.

- [ ] T087 [US2] [QUOTA] Help line with real Gemini in text mode: `uv run python livekit_textsim.py --job help_line
  --choice bundu_khan --caller-lines "What BBQ do you have?|How much is the malai boti?|Do you have sushi?|Thanks, bye"`
  → correct items, the file's price, "not on the menu" with no price, call ends, report lists the lookups. Commit the
  scrubbed report under `evals/results/help-line-<date>/`.

- [ ] T088 [US2] [SAIF] Live help-line call on `/livekit` (quickstart Stage 2 step 2), same four questions.

- [ ] T089 [US2] [SAIF] Stage 2 review (spec compliance, then code quality), secrets grep; then Saif's OK to open the Stage 2 PR
  and merge only with Saif's explicit OK.

**Checkpoint (Stage 2 / PR 2)**: US2 done; FR-003, FR-004, FR-013 (job interface), SC-004 met.

---

## Phase 6: User Story 3 - Swap speech providers and compare the two stacks (Priority: P3) (Stage 3)

**Goal**: recogniser and voice provider switches by settings only; a side-by-side latency and outcome report.

**Independent test**: switch the recogniser, then the voice, and the call still works; `compare_stacks.py` reports both stacks.

- [ ] T090 [US3] Write failing test `tests/test_dependencies.py::test_groq_plugin_pinned` (`livekit-plugins-groq==1.9.1`).

- [ ] T091 [US3] `uv add "livekit-plugins-groq==1.9.1"` (`pyproject.toml`, `uv.lock`); re-run the x86_64 Linux
  resolution from T022.

- [ ] T092 [US3] Write failing tests in `tests/test_livekit_session_factory.py` and `tests/test_config.py`
  - `test_stt_local_by_default`, `test_stt_groq_wraps_fallback_adapter_to_whisper`,
    `test_groq_without_key_refuses_with_plain_message`, `test_unknown_stt_provider_refused`;
    `tests/test_config.py::test_stt_provider_setting` (`ORDER_AGENT_STT=local|groq`).

- [ ] T093 [US3] Implement the STT provider switch in `order_agent/config.py` and
  `order_agent/heads/livekit/session_factory.py` (LiveKit `stt.FallbackAdapter` to local Whisper; plan S3).

- [ ] T094 [US3] [QUOTA] SC-005 (recogniser): `ORDER_AGENT_STT=groq`, restart the agent,
  `RUN_LIVE=1 uv run pytest tests/live/test_livekit_devserver.py::test_caller_audio_is_transcribed -q` passes; set it
  back to `local`.

- [ ] T095 [US3] Choose the free alternative voice (TTS) provider for FR-006 and record it as R18 in
  `specs/011-livekit-core/research.md`
  - Read the TTS classes of the pinned LiveKit 1.9.1 plugins (Groq TTS in `livekit-plugins-groq`, Gemini TTS in
    `livekit-plugins-google`) and each provider's free-tier terms; pick one that is free without a card. If none is,
    [SAIF] flag it to Saif before any use (FR-014) and state plainly in the PR that the voice swap is unproven.

- [ ] T096 [US3] Write failing tests in `tests/test_livekit_session_factory.py` and `tests/test_config.py`
  - `test_tts_local_by_default`, `test_tts_alt_provider_selected_by_setting` (wrapped in LiveKit's
    `tts.FallbackAdapter` with Kokoro as the fallback), `test_tts_alt_without_key_refuses_with_plain_message`,
    `test_unknown_tts_provider_refused`; `tests/test_config.py::test_tts_provider_setting` (`ORDER_AGENT_TTS=local|<R18 provider>`).

- [ ] T097 [US3] Implement the TTS provider switch in `order_agent/config.py` and
  `order_agent/heads/livekit/session_factory.py` (Kokoro stays the default, FR-006).

- [ ] T098 [US3] [QUOTA] SC-005 (voice): `ORDER_AGENT_TTS=<R18 provider>`, restart the agent,
  `RUN_LIVE=1 uv run pytest tests/live/test_livekit_devserver.py::test_agent_joins_and_opens_call -q` passes (the
  opening line is spoken by the other provider); set it back to `local`.

- [ ] T099 [US3] Write failing tests `tests/test_compare_stacks.py`
  - `test_parses_turn_latency_lines_from_both_stacks`, `test_median_and_worst_per_stage`,
    `test_outcome_and_confirmed_total_per_call`, `test_sc003_verdict_within_10_percent`,
    `test_writes_markdown_under_evals_results`.

- [ ] T100 [US3] Implement `compare_stacks.py` (`TurnLatency` per data-model.md `TurnLatency.stack`,
  `TurnLatency.call`, `TurnLatency.e2e_s`, `TurnLatency.eou_s`, `TurnLatency.stt_s`, `TurnLatency.llm_ttft_s`,
  `TurnLatency.tts_ttfb_s`; `StackComparisonReport` per data-model.md).

- [ ] T101 [US3] SC-003: `uv run python compare_stacks.py --pipecat <T066 Pipecat logs> --livekit <T066 LiveKit logs>`
  → `evals/results/compare-<date>.md`, committed. If the LiveKit audio path changed after T066 (session factory, STT,
  TTS, agent), [SAIF] repeat the four calls on both pages first. A miss is reported plainly with the per-stage
  breakdown (constitution IV), not hidden.

- [ ] T102 [US3] [SAIF] Stage 3 review (spec compliance, then code quality), secrets grep; then Saif's OK to open the Stage 3 PR
  and merge only with Saif's explicit OK.

**Checkpoint (Stage 3 / PR 3)**: US3 done; FR-006 (recogniser and voice swap), FR-009 (comparison), SC-003, SC-005 met.

---

## Phase 7: Polish and cross-cutting (ships with PR 3)

- [ ] T103 Write failing test `tests/test_readme_architecture.py::test_readme_names_jobs_layer_and_livekit_head`.

- [ ] T104 Update `README.md`: the jobs layer, both heads, how to run `/livekit`; every number cites committed
  evidence (T017, T063, T101) and limitations are stated plainly (constitution IV).

- [ ] T105 [SAIF] Constitution MINOR amendment naming the `jobs` layer in Principle I via `/speckit-constitution`,
  with Saif's OK (plan follow-up) in `.specify/memory/constitution.md`.

- [ ] T106 [SAIF] Decide with Saif whether the Pipecat page becomes secondary (spec Assumptions: only after SC-001,
  SC-002 and SC-003 are met). No code change unless he agrees.

- Follow-up (batch 6 review, 2026-12-11): `order_agent/heads/livekit/server.py` `run()` uses `livekit.agents.cli.run_app`,
  which livekit-agents 1.9.1 marks deprecated ("the rich Python CLI"); move to its replacement before upgrading
  livekit-agents.

---

## Dependencies and execution order

- Stage 1: Phase 1 → Phase 2 (S1a T005-T017, then S1b T018-T020) → Phase 3 (T021-T067) → Phase 4 (T068-T074).
  Gate A (T015-T017) must pass before any LiveKit code (T021+). T064 [SAIF] only after T061; T065-T066 only after T064;
  T070 only after T066 and T069.
- Within Phase 3: T021-T022 before every `heads/livekit` task; T029-T030 before T049-T053; T031-T046 before T053;
  T053-T058 before T059; T062 before T063.
- Stage 2 (Phase 5) starts after PR 1 is merged (T086 diffs against that merge). T075-T082 before T083; T084 then T085 before T087.
- Stage 3 (Phase 6) after PR 2. T090-T091 before T092; T095 before T096; T099-T100 before T101; T101 needs T066's logs.
- Phase 7 after T101.

### Parallel opportunities

- T023/T024 (vendor file) and T025/T026 (config) are disjoint from each other.
- T031/T032 (tools), T033/T034 (STT), T035/T036 (TTS) and T045/T046 (latency) touch disjoint files once T022 is in.
- T047/T048 (callback client) are disjoint from T049-T052 (web side).
- T075/T076 (model lookup) are disjoint from the job tasks until T077.
- Everything else runs in order (shared files: `session.py`, `web.py`, `agent.py`, `registry.py`, `run_suite.py`).

## Implementation strategy

- **MVP = Stage 1 (US1)**: core split proven unchanged (gate A), then the LiveKit head with the restaurant job (gate
  B), then deploy. Stop and review at each gate; Stage 1 ships as PR 1.
- Stage 2 adds the help line as a pure job (PR 2); Stage 3 adds provider switching and the comparison (PR 3).
- Riskiest tasks: T012 (session split; safety net T002, T011, T016, T017), T040 (O1), T062 (O2), T067/T071 (O3).

## Notes

- Task count: 106 (Stage 1: 74 = Setup 4, Foundational 16, US1 LiveKit 47, US1 deploy 7; Stage 2: 15; Stage 3: 13;
  Polish 4). T085 and T095-T098 were added, and later IDs renumbered, after the first analysis (analysis.md G1, I3);
  IDs quoted in the first-pass findings of analysis.md use the earlier numbering where marked.
- [SAIF]: T064, T066, T070, T071, T072, T074, T088, T089, T102, T105, T106; conditional: T067 and T101 (a repeat
  call), T095 (no free TTS provider).
- [QUOTA]: T017, T061, T062, T063, T065, T087, T094, T098.
