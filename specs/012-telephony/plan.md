# Implementation Plan: Phone Calls (Telephony)

**Branch**: `feat/telephony` | **Date**: 2026-12-16 | **Spec**: [spec.md](spec.md) | **Research**: [research.md](research.md)

## Summary

The LiveKit head gains a phone side. The web app reserves the one call slot as today and dispatches the agent with the
name of a saved phone. The agent dials it, and only starts the conversation once it is answered. Failed attempts are
classified and retried by code. The page watches the room. The web app is the only writer of call records. Incoming
calls reach the same agent through a LiveKit dispatch rule. A handover adds the staff phone to the room. A robot phone
tests all of it without people or a local model.

## Technical Context

Python 3.12, `livekit-api` 2.0.1 and `livekit-agents` 1.9.1 (already locked); **no new dependency**. Windows 11 for
development, Ubuntu on the trial server. Records are JSON files in `reports/phone/`.

## Constitution Check

| Principle | Result |
|---|---|
| I Headless MVC | PASS: phone code lives in `heads/livekit/phone/`; jobs, controller and model are untouched in stages 1 and 2. Stage 3 adds a job tool for handover, with the dialling behind a hook the head provides |
| II The LLM talks, code decides | PASS: the LLM never picks a phone, a retry or a result |
| III Test-first | PASS: no network in unit tests; the LiveKit API and the clock are injected |
| IV Evidence over judgement | PASS: the robot phone's own log is compared with our records |
| V Free, safe, honest | PASS: hard-capped free plan (R1); passwords in `.env`; saved phones in a git-ignored file |

## Design

**Saved phones** (`phones.yaml`, git-ignored; `phones.example.yaml` committed):

```yaml
phones:
  - {id: robot, name: Test restaurant, to: "sip:robot@203.0.113.5:5070", purpose: restaurant}
```

`to` is `sip:user@host[:port]`, or `tel:+…` which dials through `ORDER_AGENT_SIP_HOST`. Anything else is refused when
the file is read. Trunk login: `ORDER_AGENT_SIP_USER`, `ORDER_AGENT_SIP_PASSWORD`; caller name: `ORDER_AGENT_SIP_FROM`.
The page gets only id and name. No file, or no restaurant phone: the page doesn't offer phone calls.

**Outgoing call**
1. `POST /api/livekit/phone-call` `{call request, phone_id}`: the join checks, plus the phone id must exist and be a
   restaurant phone. Takes the slot, creates the room, dispatches with `phone_id` in the metadata, and returns a hidden
   watcher pass.
2. The agent accepts, connects, and dials. `heads/livekit/phone/dialer.py` runs the attempts; each change is posted to
   `/internal/livekit/phone-status` (`dialling`, `ringing`, `answered`, `waiting_retry`, `finished` with the result).
3. Answered: the session starts, linked to the phone participant. The opening timer starts now, not earlier (FR-003).
4. Not answered after the last attempt: no session, no conversation report; result posted, room deleted, call-end.
5. `DELETE /api/livekit/phone-call/{call_id}` cancels: the room is deleted, the dialler stops, result `cancelled`.

`cancelled` is a result of the call, not of an attempt, so FR-004's six attempt results stand.

**The safety checks** in `web.py` must learn about phone calls: no caller in the room is normal while dialling or
waiting to retry, and the hidden watcher must not count as the caller.

**Voicemail**: pure text matching on the far end's first lines (`heads/livekit/phone/voicemail.py`). A match before any
real exchange ends the call silently. A restaurant that says "leave it with me" must not match.

**Silence on the line**: no recognised speech from the phone for 120 s ends the call.

**Records**: `heads/livekit/phone/records.py`, written only by the web app: created at reservation, updated by status
posts, closed at call-end. Open records found at start-up are closed as `fault`. Saved names only, never addresses.

**Incoming call**: the dispatch rule's metadata says `{"phone_in": "help_line", "choice_id": …}`. The agent asks the web
app for the slot (`/internal/livekit/phone-in`); refused means the room is deleted (486). The help line gets an opening
line on the phone only. `python -m order_agent.heads.livekit.phone setup-line | remove-line` manages the trunk and rule.

**Handover** (details in contracts/phone-call.md): a `hand_over` tool on the help-line job, offered only when the head provides the hook and a staff phone is
saved. Code dials staff; answered: one line to staff, then the agent leaves and the web app keeps the slot until the
room is empty. Not answered: the tool's refusal tells the agent to say so and carry on.

**Robot phone**: `order_agent/evaltools/robot_phone/` (`sip.py` messages, `audio.py`, `phone.py`, `scripts.py`,
`__main__.py`). `phone_tests.py` runs the cases against a robot address and compares records with the robot's log. The
wrapper that starts the robot on the server stays off GitHub, in `oracle-tools/`.

## Stages

| Stage | Stories | Ships |
|---|---|---|
| 1 | US1, US2, records for outgoing calls, robot phone (answering side) | PR 1 |
| 2 | US3, records for incoming calls, robot phone (calling side) | PR 2 |
| 3 | US4 | PR 3 |
