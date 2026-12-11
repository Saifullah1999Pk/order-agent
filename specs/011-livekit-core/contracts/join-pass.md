# Contract: Join-pass endpoint (web app, behind the existing login)

`POST /api/livekit/join` — served by the same app as `/` and `/start` (bot.py's FastAPI app, behind Caddy basic
auth on the server). Plain ASGI callable in `heads/livekit/web.py` (no FastAPI import, as `page_routes.py`).

## Request

```json
{"job_id": "restaurant_order", "choice_id": "bundu_khan",
 "fields": {"what": "...", "budget_pkr": "2500", "avoid": ["chicken"], "deliver_by": "22:30"}}
```

Sent with `Content-Type: application/json` (a charset parameter is fine); anything else is refused before the body
is read, so a page on another site cannot post it without a CORS preflight. Body limit 16 KiB (as `/start`). `fields` is job-specific; the registry's `parse_request` validates it.

## Responses

| Status | Body | When |
|---|---|---|
| 200 | `{"url": "<LIVEKIT_URL>", "token": "<jwt>", "room": "call-<uuid>", "call_id": "<uuid>"}` | slot taken, room + dispatch created |
| 400 | `{"error": "bad_request", "message": "<plain text>"}` | invalid JSON, unknown job/choice, invalid fields, deliver-by too soon |
| 409 | `{"error": "busy", "message": "Someone is on a call right now, try again in a minute"}` | `CALL_SLOT` busy (either stack) |
| 413 | `{"error": "bad_request", "message": "Request too large."}` | body over the limit |
| 415 | `Content-Type must be application/json` (plain text) | not sent as `application/json` |
| 503 | `{"error": "unavailable", "message": "The call service is unavailable right now. Please try again later."}` | LiveKit not configured, unreachable, or quota refused (slot released) |

## Token

Identity `caller-<uuid>`, name `Caller`, `VideoGrants(room_join=True, room=<room>, can_publish=True,
can_subscribe=True, can_publish_data=False)`, TTL 60 s, signed with `LIVEKIT_API_SECRET`. No agent dispatch in the
token (dispatch is created by the server, see research R1/R7).

## Side effects, in order

1. `CALL_SLOT.try_acquire()` (else 409) and a `CallReservation(reserved)`.
2. `create_room(name, empty_timeout=30, max_participants=2)`.
3. `create_dispatch(agent_name="order-agent", room, metadata={"call_id", "job_id", "choice_id", "fields"})`.
4. Start the 20 s reservation timer. Any failure in 2-3 releases the slot and deletes the room.

Secrets never leave the server; the browser gets only the URL, the token and ids (FR-010).
