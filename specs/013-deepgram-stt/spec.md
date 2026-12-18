# Feature Specification: Deepgram Speech Recognition

**Feature Branch**: `feat/deepgram` (stacked on `feat/telephony`)

**Created**: 2026-12-17

**Status**: Approved by Saif 2026-12-17 ("continue"). The approach was agreed on 2026-12-17: "yeah let's do deepgram", then "sounds good" to the proposal. Deepgram through LiveKit first, Whisper as the fallback, and the default on every call if it wins.

**Input**: User description: "Add Deepgram speech recognition to the LiveKit agent, compare it with local Whisper on phone and browser audio, keep Whisper as the fallback. Free only."

## Background

On LiveKit, the agent hears callers through local Whisper ("small" model). It waits until the caller stops, then transcribes the whole segment. Two problems showed up on Saif's first real phone call (2026-12-17, Linphone, report `20261217-123240`):

- **Mishearing.** Phone audio is lower quality than browser audio. Whisper heard "chicken kari", "beef seekh kabab" three times, "2016 NJ", and one line of nonsense. It probably heard a 150 delivery fee as 250. The agent then asked about fees four times, and turned the order down because the restaurant's total didn't match what it had heard.
- **Slowness.** Recognition took 2.4 to 3.0 s per turn on the server, before Gemini even started. The median reply took about 10 s on that call, and 5.7 s on a robot phone call.

Deepgram is a hosted recogniser. It transcribes while the caller is still speaking, so the words are ready almost as soon as they stop. It has a model trained on conversational and phone audio, and it can be told which words to expect, such as the menu's dish names. LiveKit Cloud offers Deepgram through its own gateway, so no new account, key or package is needed. The free Build plan includes $2.50 of gateway credit a month. Nova-3 costs about $0.0048 a minute, which is roughly 500 minutes a month, because Gemini and the voice don't use those credits. When the credit runs out, requests are refused and nothing is charged.

## Approaches Considered

- **A. Deepgram Nova-3 through LiveKit's gateway, with Whisper as the fallback (chosen).** No account, key or new package; already supported by the pinned `livekit-agents` 1.9.1. Cost: about 500 free minutes a month, shared by every call including tests.
- **B. Deepgram with Saif's own Deepgram account.** $200 of credit with no card, roughly 40,000 minutes. Needs an account, a key in `.env` and the `livekit-plugins-deepgram` package. Kept as a settings-only step for later if 500 minutes a month is too few (FR-008).
- **C. Deepgram Flux,** which also decides when the caller has finished speaking. It would replace the turn detector, which is a bigger change to how turns work. Left for later.
- **Groq's hosted Whisper**, planned in feature 011 stage 3 (T090 to T094), is dropped for recognition. It is the same Whisper model, so it would be faster but not better on phone audio, and Groq is for testing only. This feature replaces that part of 011 stage 3.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - The agent hears with Deepgram (Priority: P1)

The server's settings say which recogniser the LiveKit agent uses: local Whisper or Deepgram. With Deepgram, the caller's words are transcribed while they speak. The job's expected words (dish names, the restaurant's name and similar) are sent as hints. Calls in the browser and by phone, for both the restaurant order and the help line, work as before.

**Why this priority**: Everything else depends on it.

**Independent Test**: A robot phone order with Deepgram on gives the right total, and the log shows Deepgram was used.

**Acceptance Scenarios**:

1. **Given** the recogniser is set to Deepgram, **When** a call starts, **Then** the caller's speech is transcribed by Deepgram, with the job's expected words as hints.
2. **Given** the recogniser is set to Whisper, or not set, **When** a call starts, **Then** it behaves exactly as today.
3. **Given** a setting with an unknown recogniser name, **When** the agent starts, **Then** it refuses to start with a plain message.

---

### User Story 2 - Whisper takes over when Deepgram can't (Priority: P2)

If Deepgram fails, is unreachable, or the month's free credit is used up, the call carries on with local Whisper instead of going deaf. The log says when and why it switched.

**Why this priority**: A call must never fail because a free allowance ran out.

**Independent Test**: With Deepgram made to fail (a deliberately broken setting, or a fake in unit tests), a call still completes on Whisper.

**Acceptance Scenarios**:

1. **Given** a call on Deepgram, **When** Deepgram stops answering in the middle of the call, **Then** the next turns are heard by Whisper and the call goes on.
2. **Given** the free credit is used up, **When** a call starts, **Then** it runs on Whisper and the log says so plainly.

---

### User Story 3 - A fair comparison decides the default (Priority: P3)

A comparison report shows, for the same audio, what Whisper and Deepgram each heard. It covers the dish names and numbers that matter, overall mistakes, and how long the words took to arrive. It uses:

- Saif's 25 saved browser recordings, as they are;
- the same 25 recordings converted to phone quality;
- the robot phone's scripted lines, heard through real phone calls, where the exact words are known;
- the audio of Saif's next real phone call.

If Deepgram wins (SC-001 and SC-002), it becomes the server's default.

**Decision 2026-12-18 (Saif):** Deepgram became the default although SC-001 and SC-002 were met only in part (see the Results section). Saif agreed ("yes let's do that") after the results below.

**Why this priority**: The switch only matters if it really helps. Awais's job description asks for STT evaluation.

**Independent Test**: The report script runs on the saved audio and writes a table. Its counts can be checked by hand on a few lines.

**Acceptance Scenarios**:

1. **Given** the saved recordings and their checked reference text, **When** the comparison runs, **Then** it reports for each recogniser how many dish names and numbers were heard correctly, the overall word error rate, and the minutes of Deepgram used.
2. **Given** live calls on each recogniser, **When** their logs are compared, **Then** the report shows the median recognition delay and the median reply time for each.

---

### User Story 4 - Saif orders by phone again (Priority: P4)

With the winning recogniser on the server, Saif repeats the phone order on Linphone. This also completes telephony's last open check (feature 012, SC-007).

**Acceptance Scenarios**:

1. **Given** the server uses the chosen recogniser, **When** Saif plays the restaurant from the script, **Then** the order is placed at the right total.

---

### Edge Cases

- The caller and the agent talk at the same time: barge-in works as today. Deepgram's early words must not make the agent stop for its own echo.
- Deepgram returns words, then corrects them: only the final words count for the conversation and the report.
- A segment that is only noise: no words, so no turn, as today.
- Whisper's spelling fixes (such as dollar prices read as rupees) and its filters for phantom lines ("thank you for watching") also apply to Deepgram's text where they make sense.
- Deepgram writes numbers as digits ("1,450"), while Whisper sometimes writes words. Price checks must read both.
- Credit runs out in the middle of a call: User Story 2.
- The help line, phone calls and text-mode tests keep working with either recogniser.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: A setting MUST choose the LiveKit agent's recogniser: `local` (Whisper, the default until the comparison is done) or `deepgram` (the default since 2026-12-18, see Results). Changing it MUST need only the setting and a restart.
- **FR-002**: With `deepgram`, the agent MUST use Deepgram Nova-3, in English, through LiveKit Cloud's gateway, with the job's expected words sent as hints.
- **FR-003**: With `deepgram`, local Whisper MUST stay loaded as the fallback. A Deepgram failure or refusal MUST move recognition to Whisper without ending the call, and MUST be logged.
- **FR-004**: The text checks that run on Whisper's output today (phantom lines, dollar prices, number reading, held replies while the caller is still speaking) MUST apply to Deepgram's text too, or be shown not to be needed for it.
- **FR-005**: The agent MUST log, for each call, which recogniser heard each turn and the seconds of audio sent to Deepgram, so the month's use can be counted.
- **FR-006**: The LiveKit agent MUST be able to save the audio it hears on a call, as the Pipecat head does today (`ORDER_AGENT_SAVE_AUDIO`), so real phone audio can be compared afterwards. It MUST be off by default, and saved audio MUST stay out of the repository.
- **FR-007**: A comparison script MUST report, for each recogniser and each audio set: dish names right, numbers right, word error rate, and Deepgram minutes used. From call logs, it MUST report median recognition delay and median reply time. The reports MUST be kept out of the repository except for a summary.
- **FR-008**: Moving later to Saif's own Deepgram account (approach B) MUST need only settings, a key and the plugin package, with no change to the jobs or the core.
- **FR-009**: The Pipecat head, text mode and every job MUST behave exactly as today when the setting is `local`.
- **FR-010**: Only free services may be used. Tests MUST use no more than 120 minutes of the month's gateway credit in total, and the comparison script MUST say how much it is about to use before it starts.

### Key Entities

- **Recogniser setting**: `local` or `deepgram`.
- **Reference text**: the checked words of each saved recording. For the robot lines it is the script; for Saif's recordings, a draft that Saif confirms only where the two recognisers disagree.
- **Comparison report**: per recogniser and audio set, the counts in FR-007.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: On the phone-quality sets (converted recordings, robot lines, Saif's phone call), Deepgram gets at least 90% of dish names and numbers right, and makes at least a third fewer mistakes on them than Whisper. On browser audio it is no worse than Whisper.
- **SC-002**: On robot phone calls, the median recognition delay is under 1.0 s with Deepgram (Whisper: 2.4 to 3.0 s), and the median reply time is at least 1.5 s shorter than with Whisper.
- **SC-003**: With Deepgram as the recogniser, the robot phone's order and failed-call cases all pass, as in feature 012.
- **SC-004**: With Deepgram made to fail, a call completes on Whisper, 3 times out of 3.
- **SC-005**: Saif completes a phone order on Linphone at the right total.
- **SC-006**: All testing for this feature uses no more than 120 minutes of the month's free gateway credit.

## Assumptions

- LiveKit's gateway credit ($2.50 a month on the free Build plan) covers Deepgram Nova-3 at about $0.0048 a minute, and refuses requests when used up instead of charging. This is checked once on the LiveKit dashboard before the first live test.
- English only, as for the rest of the project.
- If Deepgram doesn't meet SC-001 and SC-002, the setting stays, Whisper stays the default, and the report says plainly why.
- Turn detection (LiveKit's v1-mini model) stays as it is. Flux (approach C) is not part of this feature.
- The Pipecat head keeps Whisper. Switching it is not part of this feature.


## Results (2026-12-17 and 2026-12-18)

- **SC-001, in part.** After Saif checked 6 references by ear: browser numbers Whisper 20/21, Deepgram 21/21; phone-quality numbers 18/21 each (86%, under 90%); words wrong on phone-quality audio Whisper 17.6%, Deepgram 11.4% (a third fewer). Robot lines tie. Dish names: too few in the clips to tell.
- **SC-002, in part.** Server robot calls: recognition median 0.37 s (Deepgram) against 2.9 s (Whisper), met; whole reply 5.6 s against 7.0 s, 1.4 s shorter against the 1.5 s target (Gemini was slower in that run). Saif's Linphone call: about 3.3 s a reply, against about 10 s on his Whisper call the day before.
- **SC-003, met.** Robot order calls 2/2 and busy 3/3 on Deepgram.
- **SC-004, met.** A broken model: 3/3 calls moved to Whisper within a fraction of a second and placed the order.
- **SC-005, met.** Saif's Linphone order (2026-12-18): the right order and total (1,750), every price heard right; dish names still misheard ("pickup" for tikka). Common dish words were then added as key terms (`order_agent/model/dishes.py`).
- **SC-006.** About 15 gateway minutes by the decision.
- **Why the default changed anyway:** recognition is about 2.5 s faster on every turn, word mistakes are a third fewer on phone audio, numbers are no worse, and Whisper stays as the fallback.
