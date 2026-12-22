# Developer Hand-off and Research: Ready for Real Phone Numbers

Read on 2026-12-22 from this repository and the published `livekit-agents` 1.9.1 package (the version we pin). **No call
was made**: anything marked *check* is a reading of code or an expectation, to be confirmed by a test.

## Start here

1. `README.md`: "Phone calls" and "Automated phone tests".
2. `.specify/memory/constitution.md`: test-first, code decides, free services only.
3. `specs/012-telephony/` (`spec.md`, `research.md`, `contracts/phone-call.md`): why today's phone code is as it is.
4. Set up: `uv sync`, `uv run pytest`, then a browser call on `/livekit`. Next, a phone call to a SIP phone app.
5. For each stage: `/speckit-plan`, `/speckit-tasks`, then implement. Get the plan approved before writing code.

Use `ORDER_AGENT_LIVEKIT_NAME=order-agent-test` for all tests, so they never reach the live agent. Access needed: the
LiveKit project, a Gemini key, the internal token, and the robot phone's server.

## Where the code is

All under `order_agent/heads/livekit/phone/`:

| File | Does |
|---|---|
| `dialer.py` | The dial request, attempts, waits, cancel |
| `results.py` | Turns SIP errors into busy, declined, no answer or fault |
| `voicemail.py` | The phrase check (`VoicemailScreen`) |
| `live.py` | `LineWatch` acts on a voicemail; `PhoneLine.hand_over` is the handover |
| `first_words.py` | Who picked up the staff phone; it uses the phrase check too |
| `phones.py`, `line.py`, `records.py` | Saved phones, the help line's setup, call records |

Tests: `tests/test_phone_*.py`. Robot phone: `order_agent/evaltools/robot_phone/`; its cases are in `scripts.py`.

## Stage 1: `livekit.agents.voice.amd.AMD`

It sorts each turn of the far end into human, voicemail, phone menu, call screening, unavailable, wait or uncertain.

- **Use `gate_replies=False` first.** The default holds and directs the agent's replies, and does not support `say()`
  while it runs; our phone code speaks fixed lines with `say()`. The ungated mode only listens and classifies, and stops at
  the first human or machine prediction. It never leaves a message, which is what FR-007 wants.
- **Trap: gated mode leaves a voicemail message by default.** `voicemail_instructions=None` turns that off.
- **Trap: cost.** With our LiveKit Cloud keys it picks a gateway language model *and* a second recogniser by default. Both
  draw on the gateway credit that Deepgram uses. `llm=None, stt=None` uses the call's own models instead.
- **Trap: speed.** Its default limit is 2 s per prediction. `hedged_llm.py` records Gemini's free tier taking 1 to 5 s, so
  many predictions may time out as "uncertain". Measure both model choices.
- **Order of events.** Its documentation says to enter it before the phone is dialled, on a started session. We dial first
  and start the session once answered (`PhoneLine.talk`). *Check* that entering after the answer works before changing that.
- Local Whisper alone does not stream, and a recogniser passed to `AMD` must. *Check* both `ORDER_AGENT_STT` settings.
- The staff phone is checked by `first_words.py`, outside any session. A new method may not fit there; keeping the phrases
  for staff is acceptable if the plan says so.

Suggested steps: build the labelled set; score today's phrases on it; score the platform's detection on the same text;
only if it wins there, wire it in behind a setting and make live robot calls.

**Leaning**: phrases first, platform detection second. The phrases are free, instant and predictable; the model covers
wording and languages they do not.

## Stage 2: `livekit.agents.beta.workflows.WarmTransferTask`

It plays hold music, rings staff into a *separate* room, briefs them there with a language model, then moves them into the
customer's room. Staff can decline. It is in the `beta` package, so it may change between versions.

What it gives us: private briefing, hold music, decline, voicemail tool.

What it lacks compared with ours, from its dial request (`_originate_human_agent`):

- no `hide_phone_number`, `media_encryption` or `max_call_duration` (FR-011). Our encryption setting exists because phone
  apps refused calls without it (SIP 488, commit `3ff475a`);
- no ringing limit unless `ringing_timeout` is passed;
- the language model decides when staff accept, decline or are a voicemail (principle II);
- it knows nothing of our status posts, records, or the web app taking over the call (`contracts/phone-call.md`);
- it deletes the room itself when somebody leaves; our web app does that today. *Check* they do not clash.

Two ways to meet the spec:

- **A. Use the task**, overriding its dial request and joining it to our records. Less conversation code, but it depends on
  private methods of a beta class.
- **B. Keep our handover and borrow the design**: a separate staff room, a hold sound, a yes/no from staff, then
  `MoveParticipant`. More code of ours, but the protections and records stay.

**Leaning**: B, because of the missing protections. Prove `MoveParticipant` with a throwaway script first: both options
depend on it. If it does not work with SIP phones on our plan, stop and report.

New robot cases needed: staff who decline, staff who hang up during the briefing, and a check that the customer's
recording has none of the briefing.

## Stage 3: a phone company

What exists: `tel:+…` in `phones.yaml` is dialled through `ORDER_AGENT_SIP_HOST`, `_USER`, `_PASSWORD` and `_FROM`
(`dialer.py`, `dial_request`).

Known or likely gaps:

- Without `ORDER_AGENT_SIP_FROM` the caller name is `orderagent`. Phone companies generally want a number the account owns:
  make it required for `tel:` (FR-014).
- `results.py` was measured against our robot. Real networks may use other codes, for example for a switched-off phone or a
  wrong login; unknown codes become `fault`. Record what the provider sends and extend the table test-first.
- Operator announcements may be played before the answer. *Check* what LiveKit and our code do with that sound.
- `ORDER_AGENT_SIP_ENCRYPTION=allow` offers encryption. *Check* the provider accepts it; `off` is available.
- Feature 012 estimated $0.15 to $0.18 a minute for Twilio to Pakistan. Get current prices; do not rely on that figure.
- Pakistani rules on caller numbers and automated calls were **not researched**. Ask the provider before choosing.

## Definition of done, for each stage

- Failing test first; all tests pass; unit tests use no network.
- The live checks in the spec were run and their real numbers, failures included, are in Results.
- README and `contracts/phone-call.md` match the code.
- Independent review, then a pull request. Pushing and merging need the maintainer's OK.
