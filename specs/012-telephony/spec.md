# Feature Specification: Phone Calls (Telephony)

**Feature Branch**: `feat/telephony` (stacked on `feat/livekit-help-line`)

**Created**: 2026-12-16

**Status**: Approved by Saif 2026-12-16 ("yes, make sure it's all free"). Approach chosen the same day ("use whatever we can automate, so im guessing 1 here").

**Input**: User description: "Telephony: the agent makes and takes real phone-style (SIP) calls through LiveKit, for free, with as much of the testing automated as possible."

## Background

Today every call happens in a browser tab. The AI Engineer job description that mentor Awais shared asks for telephony: inbound and outbound calls over SIP, routing, transfers to a person, retries, and knowing afterwards what happened on each call. Phoning a restaurant is also what this agent was always meant to do.

Feature 011 moved the voice layer to LiveKit, which has phone calling built in. This feature uses it. The ordering rules, the help line's answers and the reports don't change.

**Proven by a throwaway test on 2026-12-16.** LiveKit Cloud dialled a small scripted "robot phone" on our server, with no phone company involved:

| Robot phone | Result |
|---|---|
| Answers | picked up 2.7 s after dialling; speech was clear in both directions, prices included |
| Busy | reported as busy after 1.1 s |
| Declines | reported as declined after 1.5 s |
| Never answers | gave up after the 12 s limit and reported as no answer |
| Nothing at that address | also reported as no answer |

Incoming calls and handing over to a person were not part of that test.

## Approaches Considered

- **A. Phone apps and a scripted robot phone, over LiveKit's SIP service (chosen).** The free plan includes 1,000 minutes a month, no phone number is needed, and every call result can be tested automatically. A person can also use a free phone app. Cost: the calls don't cross the public phone network, so real phone-line sound quality stays untested.
- **B. LiveKit's free US number.** A real number, but it only receives calls, includes 50 minutes a month, and calling it from Pakistan is an international call. It can be added later with settings only.
- **C. A phone company (Twilio) now.** It reaches real Pakistani numbers, but costs roughly $0.15 to $0.18 a minute after a trial that only reaches verified numbers. Left until Awais wants real numbers and accepts the cost. Moving to it must be a settings change (FR-012).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - The agent phones the restaurant (Priority: P1)

On the LiveKit page, the tester picks a restaurant and a goal as today, then chooses **Call by phone** and one of the phones saved on the server. That phone rings. When someone answers, the agent holds the same ordering conversation as in the browser. The page shows each step (calling, ringing, talking, ended) and then the result card.

**Why this priority**: It is the product's purpose and the first telephony item Awais's list asks for. Everything else builds on it.

**Independent Test**: The robot phone answers and plays a fixed restaurant script. The order is placed at the right total and the report matches. Saif can repeat it with a phone app.

**Acceptance Scenarios**:

1. **Given** a saved phone that answers, **When** the tester presses Call by phone, **Then** it rings, the agent speaks only after it is answered, and the confirmed total matches the prices and fees given.
2. **Given** a call in progress, **When** the restaurant hangs up before confirming, **Then** the call ends at once and the report says the call was dropped, with no order.
3. **Given** the order is confirmed, **When** the agent has said goodbye, **Then** the agent hangs up and the phone's line is released.
4. **Given** any call already in progress, in the browser or by phone, **When** someone starts another, **Then** they see the usual busy message and nothing is dialled.

---

### User Story 2 - Calls that don't get through (Priority: P2)

Real calls often fail. The agent must tell the difference between busy, no answer, declined, voicemail and a fault, try again only when that makes sense, and say plainly what happened.

**Why this priority**: An agent that phones people without handling this is not usable, and "retries" is named in the job description.

**Independent Test**: The robot phone plays each case in turn. Each produces the right result and the right number of attempts.

**Acceptance Scenarios**:

1. **Given** a busy or unanswered phone, **When** the agent calls, **Then** it tries again after a short wait, up to 3 attempts in total, and the page shows which attempt it is on.
2. **Given** a phone that is busy once and then answers, **When** the agent retries, **Then** the order goes ahead as normal.
3. **Given** a phone that declines, **When** the agent calls, **Then** it does not call again.
4. **Given** a voicemail greeting, **When** it plays, **Then** the agent hangs up without leaving a message or any order details, and the result says voicemail.
5. **Given** a retry is waiting, **When** the tester presses Cancel, **Then** no further call is made.

---

### User Story 3 - Phoning the help line (Priority: P3)

A customer calls the restaurant's help line from a phone. The agent answers with the restaurant's greeting, answers from the menu exactly as in the browser, and says goodbye when the customer does.

**Why this priority**: It proves incoming calls and routing, using a job that already exists.

**Independent Test**: The robot phone calls in, asks three questions and says goodbye. The answers are right and the report lists the questions.

**Acceptance Scenarios**:

1. **Given** the line is free, **When** a customer calls, **Then** the agent answers within a few seconds and greets them first, as people expect on a phone.
2. **Given** another call is in progress, **When** a customer calls, **Then** they get a busy signal instead of silence or a second agent.
3. **Given** a caller who doesn't know the line's password, **When** they call, **Then** the call is refused before the agent is involved.

---

### User Story 4 - Handing over to a person (Priority: P4)

On the help line, the customer asks for a person, or the agent can't help. The agent says it is connecting them and rings a saved staff phone. It tells the staff member in one sentence what the call is about, then leaves the two of them talking.

**Why this priority**: "Transfers" and "human handoff" are both named in the job description. It depends on stories 1 and 3.

**Independent Test**: Two robot phones: one calls in and asks for a person, the other answers as staff. Each hears the other and the agent has left.

**Acceptance Scenarios**:

1. **Given** a help-line call, **When** the customer asks for a person and staff answer, **Then** the two can talk, the agent stays silent and leaves, and the call continues until one of them hangs up.
2. **Given** staff don't answer or are busy, **When** the agent tries to hand over, **Then** it returns to the customer, says nobody is free, and offers to carry on helping.
3. **Given** the agent is ringing staff, **When** the customer hangs up, **Then** the staff phone stops ringing.

---

### User Story 5 - Knowing what happened on every call (Priority: P5)

For every phone call there is one record (the calls that leave none are listed in FR-011): direction, which saved phone, the job, when it started, each attempt and its result, how long people talked, whether it was handed over, how it ended, and the matching conversation report.

**Why this priority**: It covers "webhooks" and "reconciliation". Stories 1 to 4 already work without it, but nobody could audit them.

**Independent Test**: After the automated calls, every call made has exactly one finished record, and its results match what the robot phone saw.

**Acceptance Scenarios**:

1. **Given** a call of any kind has ended, **When** the records are read, **Then** there is exactly one finished record for it.
2. **Given** the agent crashes in the middle of a call, **When** it has restarted, **Then** that record is closed as a fault, not left open, and the line is free again.

---

### Edge Cases

- The restaurant answers but says nothing: the agent speaks first, as in the browser.
- The phone plays a menu ("press 1 for orders"): out of scope. The agent treats it as speech and ends politely if nobody comes on.
- The restaurant puts the agent on hold with music: the agent doesn't treat the music as words, and ends the call after a set time without speech.
- The phone service is unreachable or the month's free minutes are used up: the page says phone calls are unavailable, and nothing paid starts. Browser calls still work.
- Someone presses Call by phone twice quickly: only one phone call is made.
- The tester closes the page during a phone call: the call carries on to its normal end, and the record and report are still written.
- A phone call runs too long: the existing 30-minute limit ends it.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The system MUST place an outgoing phone call for the restaurant-ordering job, using the same rules, tools, prompts and report as the browser call, with no copied logic.
- **FR-002**: The agent MUST only call phones saved in the server's settings, chosen by name. The page and its requests MUST NOT be able to supply a number or address.
- **FR-003**: The agent MUST NOT speak before the phone is answered.
- **FR-004**: Every attempt MUST end in exactly one result: answered, busy, no answer, declined, voicemail, or fault.
- **FR-005**: Busy and no answer MUST be retried after a wait, with at most 3 attempts. Declined, voicemail and answered calls MUST NOT be retried. The tester MUST be able to cancel.
- **FR-006**: On voicemail the agent MUST hang up without giving an address, phone number or order.
- **FR-007**: The help line MUST accept incoming phone calls that carry the right username and password, and refuse all others.
- **FR-008**: The one-call-at-a-time rule MUST cover browser calls, outgoing calls (including waits between attempts) and incoming calls. An incoming call while busy MUST get a busy signal.
- **FR-009**: The help line MUST be able to hand a caller over to a saved staff phone, and MUST come back to the caller if staff don't answer. Code, not the language model, MUST decide which phone is rung.
- **FR-010**: When either side hangs up, the call MUST end on the other side and the line MUST be freed.
- **FR-011**: Each phone call MUST have one record as described in User Story 5. Records and logs MUST NOT contain phone passwords, and MUST show saved names instead of full numbers. Calls that never reach our web app leave no record: a wrong name or password (LiveKit refuses them), no free minutes left, a line set up for a job or restaurant that does not exist, and calls while our agent or web app is down (the caller hears busy, at once or after 40 seconds of ringing). LiveKit's own call list has those.
- **FR-012**: Moving to a phone company later MUST need only settings and no change to the jobs or the core.
- **FR-013**: A robot phone MUST be able to play every case above automatically: answer with a script, busy, declined, no answer, voicemail, hang up mid-call, call in, and act as staff. These tests MUST NOT need a person or the local simulator model.
- **FR-014**: Automated phone tests MUST NOT disturb the version Awais uses: test calls MUST only reach the test agent, and live calls only the live agent.
- **FR-015**: Browser calls on both pages MUST behave as they do today.
- **FR-016**: Only free services may be used. Anything that would cost money MUST be flagged to Saif first.

### Key Entities

- **Saved phone**: a name, the address to dial, and its purpose (restaurant or staff). Kept in the server's settings, never in the repository.
- **Phone call record**: one per call; see User Story 5.
- **Attempt**: one dialling of one phone, with its result and times.
- **Robot phone**: a scripted test phone that can answer, refuse, ignore or place calls.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: With the robot phone playing the restaurant, 5 of 5 phone orders finish with the correct confirmed total.
- **SC-002**: Each failed-call case (busy, no answer, declined, voicemail, hang-up mid-call, unreachable) gives the right result and the right number of attempts, in 3 runs out of 3.
- **SC-003**: The robot phone calls the help line and gets 3 correct answers out of 3, then a goodbye. A call with the wrong password is refused, and a call while busy gets a busy signal.
- **SC-004**: A handover connects the two robot phones so that each hears the other, and a failed handover returns to the caller.
- **SC-005**: After the whole automated set, every call has exactly one finished record that agrees with the robot phone's own log.
- **SC-006**: The median wait for a reply on a phone call is no more than 0.5 s longer than on a browser call with the same setup.
- **SC-007**: Saif completes one order on a real phone app, as a final check by a person.
- **SC-008**: The whole automated set uses no more than 60 of the month's 1,000 free phone minutes per run.

## Decisions (made by the agent; Saif can change any of them)

1. **Order of work: three stages, each its own pull request.** Stage 1: stories 1 and 2, plus the robot phone. Stage 2: story 3. Stage 3: story 4. Call records (story 5) grow with each stage.
2. **Retries**: 3 attempts in total, 30 seconds apart, ringing for up to 30 seconds each. All three are settings.
3. **The help line greets first on the phone.** In the browser the caller speaks first, and that stays.
4. **Handover is for the help line only.** On an ordering call the agent is the customer, so there is nobody to hand over to.
5. **Handover is a three-way call the agent then leaves**, not a transfer by the phone company, which not every provider supports. It also lets the agent return if staff don't answer.
6. **Voicemail is recognised from its wording** ("leave a message after the tone"), by code.
7. **The robot phone runs only during tests**, so no phone port stays open on the server.

## Assumptions

- LiveKit and SIP are named in the job description, so this spec names them.
- LiveKit Cloud's free plan, read on 2026-12-16, includes 1,000 third-party SIP minutes a month.
- The robot phone runs on the Oracle server because it needs a public address. The Oracle trial ends around 2027-01-06, so the automated phone tests need a new home after that.
- Speech recognition stays as it is (local Whisper). Phone sound is narrower than browser sound, so mishearing may get worse. Replacing the recogniser is planned straight after this feature.
- English only; one call at a time.
- Out of scope: real phone numbers, calling Pakistani numbers, keypad menus, text messages, call recording, several calls at once, and analytics.
