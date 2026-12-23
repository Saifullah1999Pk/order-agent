# Tasks: CI with the approved voice tests

Each task: write the tests, see them fail, write the code, see everything pass, commit.

- [x] T001 `order_agent/evaltools/voice_ci.py` and `voice_ci.py`: approved tests, the outcome table, annotations (SC-003)
- [x] T002 `.github/workflows/ci.yml`, `voiceregress.yaml`, `voice-tests/`, README; push the branch and read the run (SC-001, SC-002) (run 51241056012 green; Linux exposed 5 tests reading the real .env and a timing race in a goodbye test, both fixed)
- [x] T003 Review, findings fixed (1 important, 6 minor; research in the commit message)
