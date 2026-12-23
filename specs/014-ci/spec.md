# Feature Specification: CI with the approved voice tests

**Feature Branch**: `014-ci` (stacked on `feat/voiceregress`)

**Created**: 2026-12-23

**Status**: Approach chosen by Saif 2026-12-23 ("recommended": one workflow, two jobs).

**Input**: the voiceregress engineering plan, Milestone 2: "Run the approved tests in order-agent's CI". order-agent has
no CI at all yet.

## User Scenarios & Testing

### User Story 1 - Every change is checked (Priority: P1)

1. **Given** a push or a pull request, **When** it reaches GitHub, **Then** order-agent's unit tests run on a clean
   machine and the result shows on the commit and the pull request.

### User Story 2 - A fix cannot bring back an old mistake (Priority: P1)

1. **Given** approved voice tests in the repository and the Gemini key stored as a secret, **When** a pull request
   changes the agent, **Then** every approved transcript test is replayed against it, and a test that fails blocks the
   pull request.
2. **Given** the model could not be reached (quota used up, outage), **Then** the run shows a warning and does not
   block: an outage is not a regression.
3. **Given** no key is stored, or no test is approved yet, **Then** the job says there is nothing to run and passes.

### Edge Cases

- A test file edited after its approval: not run, counted as could-not-run (voiceregress refuses it).
- A pull request from a fork: GitHub gives it no secrets, so its voice tests do not run (nothing to run).
- An audio test in the folder: not run in CI; its clip stays private.

## Requirements

- **FR-001**: Free only: GitHub's free runners for a public repository and Gemini's free tier.
- **FR-002**: The key is never printed; it reaches only the voice job.
- **FR-003**: The voice tests run with a pinned voiceregress release, not whatever is newest.
- **FR-004**: No audio, `.env`, reports or recordings are added to the repository.

## Success Criteria

- **SC-001**: A push shows the unit tests' result; all of them pass on the clean machine.
- **SC-002**: With no key or no approved test, the voice job passes and says why nothing ran.
- **SC-003**: The decision table of the voice job (passed, failed, could not run, nothing to run) is checked by a test
  that needs no network.

## Assumptions

- Saif keeps no API key on GitHub (decided 2026-12-23): in this repository the voice job runs nothing, and the voice
  tests are run locally with `voice_ci.py`. Anyone who sets the repository up adds their own Gemini key as the secret.
  Saif approves the tests.
- Approved transcript tests are public text, which Saif allowed on 2026-12-22 (never audio).
