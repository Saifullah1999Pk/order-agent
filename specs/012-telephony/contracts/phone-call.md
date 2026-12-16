# Contract: An outgoing phone call

## Page → web app

`POST /api/livekit/phone-call` (JSON only): the join request of spec 011 plus `"phone_id"`, the id of a saved phone.
Answers like the join pass: 200 `{url, token, room, call_id}`, 400, 409 busy, 413, 415, 503. The token only lets the page
watch (hidden, no microphone, no data). An address in the request is ignored.

`GET /api/livekit/phone-call/{call_id}` → how the call is going, also after it has ended; 404 for any other id:

```json
{"phone": "Test restaurant", "step": "waiting_retry", "attempt": 1, "attempts": 3, "result": "busy", "how_ended": "",
 "outcome": "no_report"}
```

`step`: `starting`, then the agent's last status, `finished` at the end.

`DELETE /api/livekit/phone-call/{call_id}` cancels the call at any point, or hangs it up; same answer as GET.

`GET /api/livekit/jobs`: a job that can phone somebody also has `"phones": [{"id", "name"}]`, when there are any.

## Agent → web app

The dispatch metadata has `"phone_id"`. Call-start and call-end are those of spec 011. In between:

`POST /internal/livekit/phone-status` `{call_id, room, status, attempt, result, detail}`, every value a string.

| status | when | result |
|---|---|---|
| `dialling` | before each attempt; only a 200 allows it | |
| `ringing` | LiveKit says the phone rings | |
| `answered` | the conversation starts | |
| `waiting_retry` | the attempt failed and another follows | of the attempt |
| `finished` | no more attempts, or what an answered call turned out to be: `voicemail`, or `answered` with detail `silence` or `fault` | of the call |

200 taken; **409 not the current call (cancelled): the agent stops and dials nothing more**; 400 malformed.

## The record: `reports/phone/<UTC start>-<call id>.json`

`call_id, direction, phone {id, name}, job_id, choice_id, attempts_allowed, started_at, state (open|finished), step,
attempts [{number, started_at, answered_at, ended_at, result, detail}], result, how_ended, talk_secs, handed_over, outcome,
report, ended_at`

- An attempt's `result`: `answered`, `busy`, `no_answer`, `declined`, `voicemail`, `fault`. The call's: the last attempt's,
  or `cancelled`, or `fault` when the call broke off.
- `how_ended`: `completed`, `dropped`, `silence`, `voicemail`, `not_answered`, `cancelled`, `time_limit`, `fault`.
- `outcome` and `report` are the conversation's own; `no_report` when nobody answered.
