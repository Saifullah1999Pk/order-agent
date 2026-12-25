# Research: Talk to Order

## R1. How the page answers the agent

**Decision**: LiveKit RPC. The agent calls `perform_rpc(destination_identity=<caller>, method="order-agent.add_to_cart",
payload=<order JSON>, response_timeout=10)`; the widget registers the method with `room.localParticipant.registerRpcMethod`
and returns `{"status": "added"}` or `{"status": "failed", "reason": ...}`.

**Why**: it is one request and one answer, with a timeout, in both installed libraries (`livekit.rtc` with
`livekit-agents` 1.9.1: `LocalParticipant.perform_rpc`; the vendored `livekit-client` 2.26.3: `registerRpcMethod`). An
error, a timeout or a page that has left raises `RpcError` on the agent's side, which is `unknown` (FR-015).

**Alternatives**: the page posts its answer to the web app, which passes it on to the agent (two processes and a new
internal route for one answer); a data message with our own request ids and timer (RPC already is that).

## R2. The page's permission to answer

The join pass gives callers `can_publish_data=False` today, and an RPC answer is a data packet. **Decision**: the
pass for `talk_to_order` allows data; every other job's pass stays as it is. The agent acts only on the answer to its
own pending request; other data from the page is ignored.

## R3. A clear yes

**Decision**: a caller line after the read-back is a yes when its first clause is a yes word or phrase ("yes", "yeah",
"yep", "sure", "okay", "go ahead", "please do", "that's right", "correct", "add it"), with no "no", "not", "wait",
"but", "change", "remove" or "add" (another item) in the line, and no question. Anything else is not a yes, and the
agent asks again. Rules in code, tested on the spec's examples; the LLM cannot send without one.

## R4. The call limit

There is no call-length timer today. **Decision**: an optional job member `max_call_secs`, read by the session, which
starts one timer when the channel opens (as the opening timer). At the limit the job's wrap-up line is said and the
call ends as `time_limit`; an order without a yes is not sent.

## Independent review (2026-12-25, on 414cf7f)

1 critical and 5 important findings, each fixed test-first (the test seen failing on the old code):

| Found | Now |
| --- | --- |
| The time-limit line said "…is in your cart…", which the job's own cart guard dropped, so the line never ended the call | a line with nothing the guard drops; a test runs both lines through the session's speech filter |
| The cart guard dropped true sentences ("Nothing was added to your cart", "I'll put it in your cart once you say yes"), and "free from nuts" counted as a discount | a negation or something still to happen is not a claim; discounts are offers ("a free cola", "on the house", "half price", "complimentary") |
| `is_clear_yes` took "yes, with a coke", "ok let me check", "please"; refused "yes go ahead and add it", "of course" | hold, question, number and addition words are not a yes; "go ahead and", "add the order" and "of course" are; a yes that names an item or size of the catalogue changes the order (`heard_as_yes`) |
| After `failed`, any later words re-marked the old read-back as heard: a yes resent it with no new read-back | `failed` clears the read-back: a new `read_back` and yes are needed (same id for the same order) |
| A hang-up or time limit while sending reported "not sent" | the report says `unknown`: the call ended before the website answered (FR-018) |
| Allowing the page to send data also let it type to the agent (`lk.chat`) | the session takes no typed input (`text_input=False`) |

Also: the call-limit timer is cancelled by `drop` and `_end_call` even when the report cannot be written; every package
is checked when the agent starts (a broken one stops it, FR-009, FR-013, FR-016), not only per call; the RPC's own
bound is 30 s, so the package's `cart_answer_seconds` decides.

Left as they are: the read-back counts as heard in full once its words have all been said since `read_back`, also
over two turns; the shop page's own cart rules (a repeated order id, its own prices) have no JavaScript test; the
call-limit tests use short real timers.
