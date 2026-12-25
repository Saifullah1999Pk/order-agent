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
