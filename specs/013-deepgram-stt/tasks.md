# Tasks: Deepgram Speech Recognition (spec 013)

Format: `- [ ] T### [Story] [LIVE?] Description`. [LIVE] uses the gateway credit or a phone call. Tests first in every task.

## Stage 1: the switch and the fallback (US1, US2)

- [x] T001 [US1] `config.py`: `stt` accepts `local|deepgram` (and `groq` for the Pipecat head only); `deepgram_model` (`ORDER_AGENT_DEEPGRAM_MODEL`, default `deepgram/nova-3`). Tests in `tests/test_config.py`.
- [x] T002 [US1] `heads/shared/hearing.py`: `hint_terms(hint)` (at most 100 terms, 1,200 characters). Tests: both jobs' hints, sizes, limits, an empty hint.
- [x] T003 [US1] `session_factory.py`: `build_stt` and `RecogniserChain` (FallbackAdapter, gateway STT first with key terms, English, smart format, numerals; Whisper second with the session VAD; one shared `caller_speech`). `local` unchanged; `groq` refused on LiveKit with a plain message. Tests with fakes (no network).
- [x] T004 [US1] `agent.py` `stt_node`: feeds `CallerSpeech` from a streaming recogniser's interim and final events; applies `as_rupees` to final text from the gateway; records the recogniser per final transcript. `local` behaviour pinned by the existing hold tests, which must stay green unchanged.
- [x] T005 [US2] Fallback: a failing or refusing primary moves to Whisper in the same call and logs the reason (fake primary in tests). The end-of-call minutes line (FR-005) from STT metrics.
- [x] T006 [US1] Saving the caller's audio on LiveKit (FR-006): WAV and timed transcript per call, off by default.
- [x] T007 README: the setting, the fallback, the minutes line and audio saving. Full suite green.

## Stage 2: the comparison (US3)

- [x] T008 [US3] `order_agent/evaltools/stt_compare.py`: phone-quality conversion, number and dish-name scoring, word error rate, log delays. Tests on hand-checked small cases.
- [x] T009 [US3] `compare_stt.py`: the sets, the credit estimate and `--yes`, the report. A fake gateway in tests.
- [ ] T010 [US3] Draft `recordings/reference/` for Saif's 25 clips (git-ignored).

## Stage 3: live checks and the default (US1 to US4)

- [ ] T011 [LIVE] Check the gateway credit on the LiveKit dashboard (Saif); one robot order on the server's test copy with `deepgram`.
- [ ] T012 [LIVE] `compare_stt.py --yes` on all sets; Saif confirms the clips where the recognisers disagree; the report.
- [ ] T013 [LIVE] Robot order and failed-call cases with `deepgram`; 3 calls with a broken model name (SC-004); delays from the logs (SC-002).
- [ ] T014 Decide the default from SC-001 and SC-002; independent review of the branch; push.
- [ ] T015 [LIVE] With Saif's OK: update the server, audio saving on; Saif's Linphone order (SC-005, and 012's SC-007).
- [ ] T016 With Saif's OK: the PR, stacked on #15.
