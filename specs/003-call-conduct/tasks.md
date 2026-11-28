# Tasks: 003 call conduct

- [x] T001 FR-001: the over-budget refusal names the brief quantity and forbids asking for fewer; prompt line. Tests: `tests/test_call_conduct.py`.
- [x] T002 FR-002: `controller/speech.py`, wired into the voice pipeline with `LLMTextProcessor`. Tests: `tests/test_call_conduct.py`.
- [x] T003 FR-003: the refusal and the prompt say to give the budget as the reason. Tests: `tests/test_call_conduct.py`.
- [x] T005 FR-004: exact goodbye line in over-budget refusals only, after optional items (prompt keeps the order of steps). Tests: `tests/test_call_conduct.py`.
- [x] T006 FR-005: `SpokenTextGuard` speaks the goodbye line at most once. Tests: `tests/test_call_conduct.py`.
- [ ] T007 H1: `confirm_order` checks the quoted total against the numbers the restaurant said (needs a spec: number words from speech-to-text).
- [ ] T008 H2: refuse `confirm_order` after the goodbye line was spoken.
- [x] T004 LIVE: run `price_over_budget` and `happy_path`, scored by `gpt-oss-120b`, once its daily budget allows.
  - Done with spec 004's judged run (`specs/004-grounded-numbers/spec.md`, "Judged run"): price_over_budget and happy_path PASS.
