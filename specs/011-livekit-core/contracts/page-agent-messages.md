# Contract: Page ↔ agent messages (LiveKit page)

The page is a plain ES module with no build step; every server or call text goes onto the page with
`textContent`, never as HTML. It loads `/livekit/vendor/livekit-client.esm.mjs` (livekit-client 2.26.3, vendored).

## Media

- Page publishes its microphone (`echoCancellation: true, noiseSuppression: true, autoGainControl: true`).
- Agent publishes one audio track; the page attaches it to an `<audio>` element.

## Agent → page

| Channel | Content | Page use |
|---|---|---|
| text stream topic `lk.transcription` (LiveKit built-in) | text of one segment; attributes `lk.segment_id`, `lk.transcription_final`, `lk.transcribed_track_id`; sender = the speaker (agent or caller) | conversation bubbles; a segment's later chunks update its bubble; caller lines labelled "You" |
| participant attribute `lk.agent.state` | `initializing` / `listening` / `thinking` / `speaking` | status line; first non-`initializing` value = "agent joined" |
| text stream topic `order-agent.call_result` | one JSON object (below), sent before the call closes | result card |

`call_result` (generic so a new job needs no page change):

```json
{"type": "call_result", "job_id": "restaurant_order", "outcome": "ordered",
 "title": "Order placed", "reason": "...",
 "lines": [{"text": "2 x Chicken Biryani", "amount_pkr": "1800"}],
 "summary": [{"label": "Total", "value": "Rs 1,950"}, {"label": "Delivery by", "value": "22:15"}]}
```

Amounts are strings (no float). `lines` and `summary` may be empty. The restaurant job fills them from its
`CallReport` (same data as today's Pipecat card); the help line lists its lookups.

## Page → agent

None besides audio. Hang up = `room.disconnect()`; the agent session closes on caller disconnect and writes a
`call_dropped` report if the call had not ended.

## Timeouts and errors (page side)

- 30 s to connect, then 20 s for the agent to join (`lk.agent.state` seen) → "The agent did not join the call. Try
  again in a minute." and disconnect.
- `Room` disconnect before a result → "The call ended early" card if no `call_result` arrived.
- Join-pass 409/400/503 → the server's own message (contracts/join-pass.md).
