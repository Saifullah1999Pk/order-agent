# Tasks: Phone Calls (Telephony)

**Input**: spec.md, plan.md, research.md in this folder; constitution v1.0.0. Test-first: each task writes its failing
tests, then the code. **[LIVE]** uses LiveKit SIP minutes and Gemini's free quota. **[SAIF]** needs Saif.

## Stage 1: the agent phones the restaurant

- [x] T001 Settings in `order_agent/config.py`: `livekit_name` (default `order-agent`), `phones_path` (default
  `phones.yaml`), `sip_host`, `sip_user`, `sip_password` (`repr=False`), `sip_from`, `phone_attempts` 3,
  `phone_retry_secs` 30, `phone_ring_secs` 30. `server.py` and `web.py` use `livekit_name` (FR-014)
- [x] T002 `order_agent/heads/livekit/phone/phones.py`: read and check `phones.yaml`; `phones.example.yaml`; git-ignore
  `phones.yaml` (FR-002)
- [x] T003 `phone/results.py`: LiveKit errors → attempt result, for every code in research R2; which results are retried
  (FR-004, FR-005)
- [x] T004 `phone/dialer.py`: attempts, waits, ringing limit, status posts, cancel during dialling and during a wait;
  API, clock and sleep injected (US2)
- [x] T005 `phone/records.py`: one record per call, atomic writes, closing open records at start-up, names only (FR-011)
- [x] T006 `web.py`: `POST`/`DELETE /api/livekit/phone-call`, `/internal/livekit/phone-status`, the watcher pass, phones
  in the page data; double press makes one call; busy (FR-002, FR-008)
- [x] T007 `web.py` safety checks for phone calls: dialling, waiting and talking; the watcher is not the caller; the page
  closing doesn't end the call
- [x] T008 `server.py`: dial before the session, start it on answer, link it to the phone participant; failed calls end
  without a conversation report (FR-001, FR-003, FR-010)
- [x] T009 `phone/voicemail.py` and its use in the call; nothing about the order is said (FR-006)
- [x] T010 The silence limit on phone calls
- [x] T011 Page: "Call by phone" with the saved phones, live status and attempt number, Cancel, transcript and result
  card as watcher; no microphone asked for (US1). Browser calls unchanged (FR-015)
- [x] T012 Robot phone, answering side: answer with a script, busy, declined, no answer, busy then answer, voicemail,
  hang up mid-call; its own JSON log. Tested on 127.0.0.1 against a test SIP caller (FR-013)
- [x] T013 `phone_tests.py`: runs the Stage 1 cases and compares records with the robot's log (SC-001, SC-002, SC-005);
  counts SIP minutes (SC-008)
- [x] T014 README, constitution-free docs, architecture layer rules for the new modules
- [x] T015 Independent review; fixes
- [x] T016 [LIVE] One answered order with the robot phone on the server and the test agent on the PC
- [x] T017 [LIVE] The whole Stage 1 set: 5 orders, each failed-call case 3 times; open item P1
- [ ] T018 [SAIF] One order on a real phone app (SC-007); then push, PR, deploy, each with Saif's OK

## Stage 2: phoning the help line

- [x] T019 `phone/line.py` and `setup-line`/`remove-line`: trunk and rule, created or updated, password from `.env` (FR-007)
- [x] T020 `web.py` `/internal/livekit/phone-in`: the slot for an incoming call, its record, its safety checks (FR-008)
- [x] T021 `server.py`: incoming dispatch, busy signal by deleting the room, session linked to the phone participant
- [x] T022 Help line greets first on the phone only
- [x] T023 Robot phone, calling side: password login, questions, goodbye, busy signal, wrong password
- [x] T024 [LIVE] Stage 2 cases (SC-003) and review: done 2026-12-17. The PR waits for Saif's OK

## Stage 3: handing over to a person

- [x] T025 `hand_over` tool on the help-line job behind a head hook; staff phones in `phones.yaml` (FR-009)
- [x] T026 The handover itself: dial staff, one line, agent leaves, slot kept until the room is empty; staff unavailable;
  customer hangs up while staff ring
- [x] T027 Records for handovers
- [ ] T028 [LIVE] Two robot phones (SC-004) and review: done 2026-12-17. Still open: the SC-006 comparison, and the PR with Saif's OK
- [ ] T029 Remind Saif about Deepgram
