# Contract: Agent ↔ web app call-start / call-end callbacks

The LiveKit agent process tells the web app when a call starts and ends, so the one-call slot stays correct
(spec Decision 3, research R9). Both processes run on the same machine.

Base URL: `ORDER_AGENT_WEB_URL` (default `http://127.0.0.1:7860`, straight to the app, not through Caddy).
Every request carries `X-Order-Agent-Token: <ORDER_AGENT_INTERNAL_TOKEN>`; the app compares in constant time and
answers 403 otherwise. Requests that arrive with an `X-Forwarded-For` header (i.e. through the proxy) get 403 too.
Timeout 3 s, no retries for call-start, 3 retries for call-end (none after a 403).

## POST /internal/livekit/call-start

Sent from the agent server's `on_request` hook, before the job is accepted.

```json
{"call_id": "<uuid>", "room": "call-<uuid>", "job_id": "restaurant_order"}
```

| Status | Meaning | Agent action |
|---|---|---|
| 200 `{"ok": true}` | reservation matched; state → active | `req.accept()`; if the accept fails, post call-end (`no_report`) |
| 409 `{"error": "not_current"}` | no reservation, other call, or expired | `req.reject()` (no call starts) |
| no answer in 3 s / unreachable / other status | the app may have made the call active | `req.reject()`, log error, post call-end (`no_report`) |

## POST /internal/livekit/call-end

Sent from the job's shutdown callback on every ending (normal end, caller left, error, agent shutdown, a job that
could not be built: the callback is registered right after the dispatch metadata is read), and from `on_request`
as above.

```json
{"call_id": "<uuid>", "room": "call-<uuid>", "outcome": "ordered", "report": "20261210-150102.json"}
```

`outcome` is the report's outcome or `"no_report"`; `report` is the file name only (no path). Response 200
`{"ok": true}` always (idempotent; an unknown or already-ended call is ignored). The app releases `CALL_SLOT` and
clears the reservation.

## Safety nets in the web app

- Reserved for 20 s without call-start → release, delete room (the page shows "The agent did not join...").
- Active → from 60 s after call-start, check `list_participants` every 60 s; two answers in a row with the room
  gone, no agent or no caller in it → release (one alone may be a page reconnecting). An answer with both resets
  the count.
- Active and LiveKit cannot be asked (error, unreachable) → keep the slot; release 30 min after call-start if it
  still cannot be asked (a call LiveKit reports in use keeps the slot however long it runs).
