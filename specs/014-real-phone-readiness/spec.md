# Feature Specification: Ready for Real Phone Numbers

**Feature Branch**: `feat/real-phone-readiness` (one branch and pull request per stage)

**Created**: 2026-12-22

**Status**: Draft, for Awais's approval. Stage 3 is blocked until Awais answers the open decisions below.

**Input**: User description: "Three small telephony specs for a new developer: real phone number through a SIP provider, evaluate LiveKit AMD against our voicemail check, evaluate LiveKit WarmTransferTask against our staff handover"

**Developer hand-off**: [research.md](research.md) has the code to read, what is already known, and the traps.

## Background

Feature 012 gave the agent phone calls: it phones restaurants, answers the help line and hands customers over to staff. It was tested with phone apps and a scripted robot phone. Three gaps remain before real use:

1. **Voicemail is recognised by a fixed list of English phrases.** Real greetings vary, and operators in Pakistan may play them in Urdu. A missed voicemail means the agent talks to a machine.
2. **The handover to staff is basic.** The customer hears the agent's introduction to staff, there is no hold sound, and staff cannot decline.
3. **No call has crossed the public phone network.** The setting for a phone company exists but is untested.

The phone platform we already use now ships its own answering-machine detection and staff transfer. Feature 012's research does not mention either. This feature finds out whether they are better than ours, and adopts them only if they are.

## Open Decisions (Awais)

Stages 1 and 2 can start without these.

| # | Decision | Recommendation |
|---|---|---|
| D1 | Which phone company, and who owns the account? | The developer compares two or three on price to Pakistani mobiles, caller-number rules and trial terms. Awais picks. The company owns the account, not the developer |
| D2 | What may be spent? The project constitution (principle V) allows only free services | A small prepaid balance with automatic top-up off, and a written exception recorded in the plan |
| D3 | Which numbers may be called? | Only phones of team members who have agreed. Real restaurants need a separate decision |

## User Scenarios & Testing *(mandatory)*

### User Story 1 - The agent recognises a machine (Priority: P1, Stage 1)

When a voicemail or an operator announcement answers, the agent hangs up without giving an address, a phone number or an order. When a person answers, the agent never mistakes them for a machine.

**Why this priority**: Real numbers will reach real voicemails, so it must come before Stage 3. It is also a self-contained first task that teaches the call flow.

**Independent Test**: A labelled set of greetings is run through today's check and the platform's. A report shows the mistakes of each.

**Acceptance Scenarios**:

1. **Given** a labelled set of machine greetings and people's first lines, **When** the comparison runs, **Then** it reports, for each method, machines missed, people taken for machines, and the time to decide.
2. **Given** the chosen method, **When** a voicemail answers, **Then** the agent hangs up, leaves no message, and the record says voicemail.
3. **Given** the chosen method, **When** a person answers, **Then** the conversation goes on as today, with no added silence that a caller would notice (SC-003).
4. **Given** the chosen method fails or is slow, **When** a call is answered, **Then** the call falls back to today's phrase check and does not break.

---

### User Story 2 - A proper handover to staff (Priority: P2, Stage 2)

A customer asks for a person. They hear that they are being connected, then a hold sound. Meanwhile the agent tells staff privately what the call is about. Staff accept and are connected, or decline and the agent returns to the customer.

**Why this priority**: It improves something that already works, so it is worth less than Stages 1 and 3 but can proceed while Stage 3 waits for decisions.

**Independent Test**: Two robot phones, one as customer and one as staff. The customer's recording contains no part of the staff briefing.

**Acceptance Scenarios**:

1. **Given** a customer asks for a person, **When** staff answer, **Then** staff hear a short briefing that the customer cannot hear.
2. **Given** staff accept, **When** they are connected, **Then** both hear each other, the agent leaves, and the call continues until one hangs up.
3. **Given** staff decline, are busy, do not answer, say nothing, or a voicemail answers, **When** the attempt ends, **Then** the agent returns to the customer and says nobody is free.
4. **Given** staff are ringing or being briefed, **When** the customer hangs up, **Then** the staff call ends too.

---

### User Story 3 - A call to a real phone number (Priority: P3, Stage 3)

The tester picks a saved phone with a normal number and presses **Call by phone**. A real phone rings, the order is placed as in feature 012, and the call record says what happened and roughly what it cost.

**Why this priority**: It is the biggest gap, but it waits for D1 to D3 and for Stage 1. **Move it ahead of Stage 2 as soon as the decisions are made.**

**Independent Test**: A team member answers their own mobile and plays the restaurant from the script.

**Acceptance Scenarios**:

1. **Given** a saved real number, **When** the tester calls it, **Then** it rings showing our number, and the order is placed at the right total.
2. **Given** a real phone that is busy, declines, does not answer, or is switched off, **When** the agent calls, **Then** the record has the right result and the number of attempts follows feature 012's rules.
3. **Given** the prepaid balance is used up or the login is wrong, **When** the agent calls, **Then** the page says phone calls are unavailable and browser calls still work.
4. **Given** the phone-company settings are missing or incomplete, **When** a real number is called, **Then** nothing is dialled and the message says which setting is missing, without showing its value.

### Edge Cases

- A greeting that starts like a person ("Hello, this is Bundu Khan…") and becomes a voicemail.
- A person who says a machine-like sentence ("leave your number and I'll call back").
- An operator announcement played before the call counts as answered: it must not become a conversation or an extra charge.
- A keypad menu ("press 1 for orders"): recognised as a machine and ended. Pressing keys is out of scope.
- The far end is silent: today's behaviour stays.
- Staff hang up in the middle of the briefing: treated as not free.
- The agent crashes during a handover: no call is left open, as today.
- The provider changes the caller's number or refuses it: the record shows a fault, not "no answer".

## Requirements *(mandatory)*

### Functional Requirements

**All stages**

- **FR-001**: The order rules, prompts, tools and browser calls MUST NOT change.
- **FR-002**: Every rule of feature 012 MUST still hold: saved phones only, one call at a time, at most 3 attempts, one finished record per call, and no numbers or passwords in records or logs.
- **FR-003**: Each replacement MUST be chosen by a setting, so that going back to today's behaviour needs only the setting and a restart. The losing version MUST be removed once Awais accepts the result, so that two are not maintained.
- **FR-004**: Each comparison MUST end in a written decision in this spec's Results section, with its evidence committed and free of personal data. "Keep ours" is a valid result.

**Stage 1: voicemail**

- **FR-005**: The labelled set MUST hold at least 30 machine greetings and 30 people's first lines that are not in today's tests, including operator announcements and Urdu or mixed Urdu and English. It MUST be fixed before either method is scored.
- **FR-006**: The comparison MUST cover three options: today's phrases, the platform's detection, and phrases first with the platform's detection for what they do not catch.
- **FR-007**: The agent MUST NOT leave a message or say an address, phone number or order to a machine.
- **FR-008**: The model MAY classify the greeting, but code MUST decide what happens next. The plan MUST justify this against constitution principle II.

**Stage 2: handover**

- **FR-009**: The customer MUST NOT hear the staff briefing, and MUST hear a hold sound instead of silence.
- **FR-010**: Staff MUST be able to decline. Code MUST still choose which phone is rung, and at most two tries are allowed per call.
- **FR-011**: The staff call MUST keep today's protections: hidden number, call-length limit, ringing limit and the encryption setting.
- **FR-012**: The web app MUST still own the call after the agent leaves, and end it when either side hangs up.

**Stage 3: real numbers**

- **FR-013**: Moving to the phone company MUST need only settings, as feature 012 FR-012 promised. Any code change this turns out to need MUST be listed in Results.
- **FR-014**: The caller's number MUST be one the account may use. A missing one MUST be reported before dialling.
- **FR-015**: Nothing may be dialled through the phone company until D1 to D3 are recorded here. Spending MUST be capped by a prepaid balance with top-up off.
- **FR-016**: Only consenting team members' phones may be called.
- **FR-017**: The README MUST explain how to set up the phone company, the cost per minute, and how to turn it off.

### Key Entities

- **Labelled greeting**: the words, whether a person or a machine said them, the language, and where they came from.
- **Comparison report**: mistakes and delays of each option.
- **Phone company account**: owner, prepaid balance, caller number; its login is only in the server's settings.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: The chosen voicemail method takes no person in the labelled set for a machine.
- **SC-002**: A new method is adopted only if it misses at most half as many machines as today's check. Otherwise ours stays.
- **SC-003**: On robot calls answered by a person, the median wait for the agent's first words grows by no more than 0.5 s.
- **SC-004**: The voicemail robot case gives the right result 3 times out of 3, and the robot's recording holds no order details.
- **SC-005**: In 3 out of 3 handovers the customer's recording has none of the briefing, and both sides hear each other afterwards.
- **SC-006**: Each failed handover (declined by voice, busy, no answer, silent, voicemail) returns to the customer, 3 times out of 3.
- **SC-007**: 5 of 5 calls to team members' real phones finish with the correct total.
- **SC-008**: Busy, declined, no answer, switched off and voicemail on a real phone each give the right result, 2 times out of 2.
- **SC-009**: Recognition of dish names and prices on those real calls is reported next to feature 013's figures.
- **SC-010**: Spending stays within D2.

## Out of Scope

Calling real restaurants, receiving calls on a real number, keypad menus, call recording for production, several calls at once, a conversation in Urdu, and replacing the speech recogniser, voice or language model.

## Assumptions

- The developer works test-first and through Spec Kit, as the constitution requires.
- The robot phone needs a machine with a public address. The Oracle trial server that hosts it ends around 2027-01-06 (feature 012). **Live robot checks after that need a new host, so arrange one now.**
- The free monthly allowances (phone minutes, recognition credit) are shared with everybody's tests.
- Platform features are judged at the version the project pins. Upgrading it is a separate change.

## Results

To be filled in by the developer after each stage.
