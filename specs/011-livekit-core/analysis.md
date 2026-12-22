# Specification Analysis Report: 011 LiveKit Voice Core with Pluggable Jobs

Date: 2026-12-11. Inputs: spec.md, plan.md, tasks.md (with data-model.md, research.md, quickstart.md, contracts/) and
`.specify/memory/constitution.md` v1.0.0. No `.specify/extensions.yml`, so no hooks ran.

`/speckit-analyze` is read-only. The first pass was made on tasks.md as first generated (101 tasks). Afterwards, outside
the analysis, the CRITICAL and HIGH findings were fixed in the artifacts and the checks were run again (see "Fixes
applied and re-check"). Task IDs marked "(old)" use the first numbering. The final tasks.md has 106 tasks.

## First-pass findings

| ID | Category | Severity | Location(s) | Summary | Status |
|----|----------|----------|-------------|---------|--------|
| C1 | Constitution (I) | CRITICAL | plan.md structure + Principle I row; data-model.md JobDescriptor; contracts/page-data.md; tasks T019, T030 (old) | The jobs layer imported `heads/shared` (`restaurant_for_page`, `menu_request`), reversing the dependency direction. | Fixed: both moved into `jobs/restaurant_order/{page,request}.py`; the heads re-export them |
| I1 | Inconsistency | HIGH | plan.md, research.md | The Oracle trial server was described as ARM; it is x86_64 (AMD EPYC, VM.Standard.E5.Flex, 4 vCPU, 16 GB). | Fixed (T022 checks the x86 wheels) |
| G1 | Coverage gap | HIGH | spec FR-006; plan S3; tasks (old T089-T093) | FR-006 covers swapping the recogniser **or the voice**; only an STT switch was planned. | Fixed: T095-T098 add the TTS switch |
| I2 | Inconsistency | HIGH | spec FR-004, US2 AS3; data-model HelpLineReport.outcome; T077/T078 | Caller-ends wording conflicted with the agent `end_call` tool; outcomes were undefined. | Fixed: caller says goodbye → closing line + `end_call` → `answered`; caller hangs up first → `call_dropped` |
| I3 | Task rules | HIGH | T084 (old) | One task held both the failing test and the code. | Fixed: split into T084 + T085 |
| U1 | Untestable gate | HIGH | quickstart gate A | `replay_calls.py` with no `--base` would compare the split with itself and always pass. | Fixed: `--base main` |
| I4 | Inconsistency | MEDIUM | spec Assumptions vs research R13/O4; T064 | "1,000 agent minutes" and "account at build start" were wrong for a self-hosted agent. | Fixed 2026-12-11: spec now says 5,000 participant minutes (about 2,500 call-minutes), account after Stage 1's offline tests |
| I5 | Inconsistency | MEDIUM | quickstart Stage 3 vs T101 | The quickstart asked for a repeat of the four calls; the tasks reuse the T066 logs. | Fixed 2026-12-11: quickstart reuses the T066 logs unless the audio path changed |
| I6 | Terminology | MEDIUM | contracts/job-interface.md; data-model.md | The generic session uses restaurant names for any caller (`restaurant_spoke`, role `restaurant`). | Open: accepted for Stage 1; add neutral aliases with the tax job |
| I7 | Ambiguity | MEDIUM | constitution I; spec Decision 2; SC-004; T086 | Stage 2's `model/menu_lookup.py` counts as "core" under the constitution's wording but not under Decision 2's. | Open: say which applies in the Stage 2 PR, or move the lookup into `jobs/help_line/` |
| G2 | Non-functional gap | MEDIUM | plan FR-012; research R16; T043/T063 | Preemptive generation may add Gemini requests on the free tier, and nothing measures it. | Open: count Gemini requests per scenario in T063 against T017 |
| U2 | Underspecification | MEDIUM | T016, T020, T059; replay_calls.py | The replay rebuilds only the Model's OrderSession, so it can't catch a controller-split regression; the safety net is T002, T011 and T017. | Open: say so in the Stage 1 PR |
| L1 | Underspecification | LOW | spec Decision 5 vs Decision 3 | The deploy wasn't named in Stage 1. | Fixed 2026-12-11 |
| L2 | Ambiguity | LOW | spec edge case "several seconds" | Vague; maps to today's 3.0 s. | Open, no action |
| L3 | Constitution scope | LOW | T068-T069 | The off-repo deploy script is checked only with `bash -n`. | Open, no action |
| L4 | Test-first nuance | LOW | T083 | The integration tests are expected to pass on first run; the defect path is stated. | Open, no action |
| L5 | Tech constraint | LOW | constitution "Speech is local"; T090-T098 | Optional cloud STT/TTS settings; the default stays local. Groq is a testing-only provider. | Open: mention in T105 |
| L6 | Task granularity | LOW | T067 | The conditional turn-default change puts its test inside the same task. | Open: split if O3 triggers |
| L7 | Architecture checks | LOW | livekit_textsim.py, compare_stacks.py | The top-level scripts are outside the layer checker. | Open: accepted in the plan's complexity table |
| L8 | Underspecification | LOW | T067, T071 vs research O3 | The O3 thresholds (two or more calls; 0.3 s) aren't in research. | Open: record them when acting on O3 |

No duplication findings. No unresolved placeholders (`<run>`, `<date>`, `<server>` and `<R18 provider>` are run-time values).

## Coverage summary (final numbering)

| Requirement | Task IDs |
|---|---|
| FR-001 | T015-T017, T020, T051, T059 |
| FR-002 | T002, T005-T017, T027-T028 |
| FR-003 | T005-T006, T009-T012, T029-T030, T081-T082, T086 |
| FR-004 | T011, T077-T083, T087-T088 |
| FR-005 | T011, T031-T032, T041-T042, T053-T054 |
| FR-006 | T043-T044, T090-T098 |
| FR-007 | T025-T026, T065 |
| FR-008 | T049, T051, T060-T061 |
| FR-009 | T045-T046, T099-T101 |
| FR-010 | T049-T052, T068, T070 |
| FR-011 | T057-T058, T062-T063 |
| FR-012 | T033-T042 (O1 = T039-T040) |
| FR-013 | T031, T049, T053 (plan/research R17 describe how) |
| FR-014 | T064, T095 |
| SC-001 | T062-T063 (vs T017) |
| SC-002 | T066 (SAIF) |
| SC-003 | T066, T101 |
| SC-004 | T083, T086-T088 |
| SC-005 | T065, T094, T098 |
| SC-006 | T068-T072 (SAIF) |

Every edge case is covered: media service down (T049, T061); agent down (T049, T055, T060); caller leaves (T053,
T060); silent caller (T011, T041); barge-in (T041); phantom phrases (T033); LLM limit (T041); minutes used up (T049);
pass reused or expired (T049, T051, T060).

## Constitution alignment

- **I:** C1 fixed; T003-T004 enforce the layer rules; the jobs layer is justified in the complexity table; MINOR amendment in T105.
- **II:** tools go through Job.dispatch; refusals are normal results; the help-line price guard is code.
- **III:** every implementation task has a failing-test task before it; test edits change import paths only; no network in tests.
- **IV:** same checks and judge; README numbers cite evidence; read the replay gate with U2 in mind.
- **V:** the Build plan's hard cap, FR-014 flags, secrets grep, scrubbed evidence.
- **Workflow:** one PR per stage with review; PRs and merges are SAIF.

## Metrics

| Metric | First pass | After fixes |
|---|---|---|
| Requirements | 20 (14 FR + 6 SC) | 20 |
| Tasks | 101 | 106 |
| Coverage | 95% (FR-006 partial) | 100% |
| CRITICAL | 1 | 0 |
| HIGH | 5 | 0 |
| MEDIUM / LOW open | 6 / 8 | 4 / 7 |

## Next actions

No CRITICAL or HIGH findings remain, so implementation may start at T001. U2 and I7 go into the PR descriptions;
G2, L6 and L8 are for the runs that act on them.
