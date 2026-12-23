# Implementation Plan: CI with the approved voice tests

**Architecture:** one GitHub Actions workflow, `.github/workflows/ci.yml`, with two jobs on every push and pull request.
`unit` runs the unit tests (`uv sync --locked`, `uv run pytest`), no secrets. `voice` gets the Gemini key from the
repository secret `GOOGLE_API_KEY` and runs `voice_ci.py` with a pinned voiceregress (`v0.1.0` from GitHub, installed
only for that step with `uv run --with`). `voice_ci.py` is a thin script; the decision lives in
`order_agent/evaltools/voice_ci.py`, plain Python with no voiceregress import, so it is unit-tested offline.
**Spec:** `specs/014-ci/spec.md`. **Constitution check:** passes. III: the decision is test-first and offline. IV: an
outage or quota failure (exit 2) is not counted as the bot's failure. V: free runners and Gemini's free tier; the key
only in GitHub's secret store and the voice job's environment.

## Files and interfaces

| File | Holds |
| --- | --- |
| `.github/workflows/ci.yml` | jobs `unit` and `voice`; actions pinned by commit (as voiceregress's CI) |
| `order_agent/evaltools/voice_ci.py` | `approved_tests(folder) -> list[Path]` (test files holding an `approval:`; audio tests left out); `outcome(has_key, approved, exit_code) -> Outcome(exit, message, level)`: nothing to run 0 notice, passed 0, failed 1 error, could not run 0 warning; `main(argv, run=subprocess.run)` prints GitHub annotations |
| `voice_ci.py` | the script: `uv run --with "voiceregress @ git+...@<v0.1.0 commit>" python voice_ci.py` (no `[livekit]` extra: a second LiveKit install hid `livekit.plugins`) |
| `voiceregress.yaml` | the project config: LiveKit replay target, the rules and redaction of `first-voice-test` |
| `voice-tests/` | approved transcript tests (empty until Saif approves; a README line says what goes there) |
| README | the CI and how to add the key |

## Review focus

1. The key never reaches the `unit` job or a log line; a fork's pull request runs nothing.
2. Exit 2 never turns into a pass silently: it is a visible warning on the run.
3. A test edited after approval is still found (it holds `approval:`) and voiceregress reports it as not approved.
4. The unit suite on Linux: tests that assume Windows paths, models or files that are not in the repository.
