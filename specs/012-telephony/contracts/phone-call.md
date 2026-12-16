# Contract: Phone calls

The first parts are about calls the agent makes; "A customer's call" is about those it takes.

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

## A customer's call

`python -m order_agent.heads.livekit.phone setup-line | remove-line` makes, updates or removes the line: an inbound trunk
(`numbers`: ORDER_AGENT_LINE_NAME; login: ORDER_AGENT_LINE_USER and _PASSWORD, 12 characters or more) and a dispatch rule, both
named `<ORDER_AGENT_LIVEKIT_NAME> phone-in`. Nothing with another name is touched.

LiveKit puts each caller in a room of their own, `<ORDER_AGENT_LIVEKIT_NAME>-phone-in_<line name>_<random>`, and dispatches the
agent with the metadata `{"phone_in": "help_line", "choice_id"}`. The call id is made from the room's name, so every process
has the same one; no record and no log line of ours holds the room's name.

`POST /internal/livekit/phone-in` `{room, job_id, choice_id}`, instead of call-start and before the job is accepted:

| Answer | Meaning | The agent |
|---|---|---|
| 200 | the call has the slot; its record is open (also when the same call is offered again) | accepts the job |
| 409 | another call has it; this one has a finished record, `busy` | deletes the room: the caller hears 486 |
| 400 | not a call to our line | deletes the room |
| none, other | it is not known who has the slot | deletes the room, posts call-end |

From then on it is a phone call like the others: `phone-status` with attempt 1 (`alive`, `answered`, `finished` with
`no_answer`, `fault`, or `answered` and detail `silence`), call-end, the check-ins, and the line taken down the same way. The
agent joins the room only when it can speak, and makes the greeting's sound before that. LiveKit answers the phone when the
agent's sound is there; the greeting starts once the phone's `sip.callStatus` is `active`, without an LLM request. A caller
who leaves before that was not answered.

### Handing over to a person

Offered to the job only on a customer's call, and only when `phones.yaml` has a staff phone; the first one is rung. The job
gives two lines (controller/job.py `HandOver`) and gets yes or no; the LLM sees no name and no address. More `phone-status`
posts, with the number of the try in `attempt`:

| status | when | result, detail |
|---|---|---|
| `staff_dialling` | before the staff phone is rung; only a 200 allows it | detail: the saved phone's id; 400 if it is not a staff phone |
| `staff_finished` | nobody was connected; the customer is still with the agent, or has gone (detail `cancelled`). It takes back a `handed_over` whose answer got lost | `busy`, `declined`, `no_answer` (detail `silent`, `left`, `cancelled`, or a code), `voicemail`, `fault` |
| `handed_over` | somebody is there and has heard who is waiting | `answered`; posted until the answer is 200 |

1. The staff phone joins the customer's room as `staff` and rings for at most 25 s. Whoever picks up has 10 s for a first
   word. Unless the call is handed over, the staff phone is always hung up, alone, whatever went wrong; the customer stays.
   Nothing is dialled once the customer has left.
   While this runs the agent does not listen to the customer, and nothing that is said goes to the LLM or the transcript.
2. After the 200 to `handed_over` the agent writes its report, posts call-end with the outcome `handed_over`, which only adds
   the report to the record, and leaves **without deleting the room**. From that call-end on, or once the agent has not checked
   in for 20 s, **the web app owns the call**. A call-end with another outcome means that the agent never heard the 200: it ends
   the call as usual.
3. The web app asks LiveKit every 5 s and ends the call when fewer than two phones are in the room. The 30-minute limit from
   the call's start holds, the slot is kept until the room is gone, and a restart ends the call like any other left open.
4. If the customer hangs up while the staff phone rings, the agent deletes the room at once.

## The record: `reports/phone/<UTC start>-<call id>.json`

`call_id, direction, phone {id, name}, job_id, choice_id, attempts_allowed, started_at, state (open|finished), step,
attempts [{number, started_at, answered_at, ended_at, result, detail}], result, how_ended, talk_secs, handed_over, staff {id, name}, staff_attempts [as attempts], outcome,
report, ended_at`

- `direction`: `outgoing` or `incoming`. An incoming call has `phone` `{"id": "line", "name": "Help line"}` and one attempt,
  which starts when it rings; `not_answered` with result `busy`, or `no_answer` when the caller gave up.
- An attempt's `result`: `answered`, `busy`, `no_answer`, `declined`, `voicemail`, `fault`. The call's: the last attempt's,
  or `cancelled`, or `fault` when the call broke off.
- `handed_over`: true from the moment both were connected; `talk_secs` then runs to the end of their call.
- `how_ended`: `completed`, `handed_over`, `dropped`, `silence`, `voicemail`, `not_answered`, `cancelled`, `time_limit`, `fault`.
- `outcome` and `report` are the conversation's own; `no_report` when nobody answered.
