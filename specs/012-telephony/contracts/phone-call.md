# Contract: An outgoing phone call

## Page → web app

`POST /api/livekit/phone-call` (JSON only): the join request of spec 011 plus `"phone_id"`, the id of a saved phone.
Answers like the join pass: 200 `{url, token, room, call_id}`, 400, 409 busy, 413, 415, 503. The token only lets the page
watch (hidden, no microphone, no data). An address in the request is ignored.
403 when the browser says the request comes from another site (`Origin`); the join pass and DELETE do the same.

`GET /api/livekit/phone-call/{call_id}` → how the call is going, also after it has ended; 404 for any other id:

```json
{"phone": "Test restaurant", "step": "waiting_retry", "attempt": 1, "attempts": 3, "result": "busy", "how_ended": "",
 "outcome": "no_report"}
```

`step`: `starting`, then the agent's last status; `ending` while the line is being taken down; `finished` once the phone is
off the line, the record is closed and the next call may start.

`DELETE /api/livekit/phone-call/{call_id}` cancels the call at any point, or hangs it up; same answer as GET, within about
5 s: `ending` if the line is not down yet.

`GET /api/livekit/jobs`: a job that can phone somebody also has `"phones": [{"id", "name"}]`, when there are any.

## Agent → web app

The dispatch metadata has `"phone_id"`. Call-start and call-end are those of spec 011. In between:

`POST /internal/livekit/phone-status` `{call_id, room, status, attempt, result, detail}`, every value a string.

| status | when | result |
|---|---|---|
| `alive` | every 5 s from the job's start to its end, whatever else happens; not recorded | |
| `dialling` | before each attempt; only a 200 allows it | |
| `ringing` | LiveKit says the phone rings | |
| `answered` | the conversation starts | |
| `waiting_retry` | the attempt failed and another follows | of the attempt |
| `finished` | no more attempts, or what an answered call turned out to be: `voicemail`, or `answered` with detail `silence` or `fault` | of the call |

200 taken; **409 not the current call, at any time: the agent hangs up and dials nothing more**; 400 malformed. No
answer changes nothing, except that nothing is dialled without a 200.

## Taking the line down

A phone is off the line only when LiveKit says its room is gone (or was never there).

- The agent deletes the room however its job ends, before call-end. If a dial request was under way it waits for it and
  deletes the room again, since the request may have opened it again.
- The web app deletes it too, keeps the call slot and tries again until it is gone (after 30 s with an error in the log).
  After a cancel or the 30-minute limit it also waits up to 15 s for the agent's call-end and then deletes once more.
- An agent that has not checked in for 20 s (60 s before its first time) is taken for dead: the call ends as a fault.
- After a start the web app does this for every record still open, before any new call. Only one that got its port does.

## The record: `reports/phone/<UTC start>-<call id>.json`

`call_id, direction, phone {id, name}, job_id, choice_id, attempts_allowed, started_at, state (open|finished), step,
attempts [{number, started_at, answered_at, ended_at, result, detail}], result, how_ended, talk_secs, handed_over, outcome,
report, ended_at`

- An attempt's `result`: `answered`, `busy`, `no_answer`, `declined`, `voicemail`, `fault`. The call's: the last attempt's,
  or `cancelled`, or `fault` when the call broke off.
- `how_ended`: `completed`, `dropped`, `silence`, `voicemail`, `not_answered`, `cancelled`, `time_limit`, `fault`.
- `outcome` and `report` are the conversation's own; `no_report` when nobody answered.
