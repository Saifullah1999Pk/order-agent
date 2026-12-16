# Research: Phone Calls (Telephony)

Everything marked **tested** ran on 2026-12-16 against LiveKit Cloud with throwaway scripts (a robot phone on the
trial server, UDP). Nothing was left behind: no trunk, no rule, no open port.

## R1. Is it free? (Saif: "make sure it's all free")
- **Decision**: LiveKit Cloud Build plan only. No phone company, no rented number, no LiveKit Inference.
- **Evidence**: pricing page: 1,000 third-party SIP minutes a month on Build. Quotas page: "For projects on the free
  Build plan, the included allowance acts as a hard cap. After you exceed it, new requests fail rather than incurring
  overage charges." Metering: 10-second minimum per session.
- **Consequence**: a used-up allowance must show as "phone calls are unavailable" (result `fault`), and browser calls
  must keep working. Each leg counts: a handover is two SIP legs.

## R2. Calling out
- **Decision**: `CreateSIPParticipant` with an inline trunk (`SIPOutboundConfig(hostname, transport, auth)`), from the
  agent process, `wait_until_answered=True`, `ringing_timeout` from settings.
- **Tested**: `hostname="<ip>:<port>"`, `sip_call_to="<user>"` reaches a bare SIP address with no phone company.
  Answered after 2.7 s; audio understood in both directions.
- **Results (tested)**: 486 → `SipCallError` `sip_status_code` 486; 603 → `SipCallError` 603; no answer → CANCEL is sent
  and `ServerError` `canceled`/408 at the ringing timeout; nothing listening → the same 408 (cannot be told apart from
  no answer). Other 4xx/5xx → fault. LiveKit docs also list 480 and 408 from the far end as no answer.
- **Rejected**: stored outbound trunks (need lifecycle management; propagation delay).

## R3. Calling in
- **Decision**: one stored inbound trunk (a line name in `numbers`, username and password) and one individual dispatch
  rule naming the agent, with `hide_phone_number`. Created or updated by an explicit command, not at every start.
- **Changed in Stage 2**: the rule is LiveKit's *callee* rule with `randomize`, not the individual one the tests used: even
  with `hide_phone_number` the individual rule puts the caller's last four digits in the room's name (livekit/protocol
  `sip/sip.go`, read 2026-12-16). Both give each caller a room of their own.
- **Tested**: wrong password → 401 in 0.3 s, no room created. Right password → 180 Ringing until someone in the room
  subscribes and publishes, then 200. A new trunk needs a few seconds to propagate.
- **Busy signal (tested)**: deleting the room while it rings gives the caller `486`. So the agent, refused a slot by
  the web app, deletes the room.

## R4. Handover
- **Decision**: add the staff phone to the caller's room with `CreateSIPParticipant`, then the agent leaves.
- **Tested**: after the third party (we) left, both phones stayed connected and heard each other. The room lives on
  while SIP participants are in it.
- **Rejected**: `TransferSIPParticipant` (SIP REFER): needs provider support, and the agent cannot come back.

## R5. Who may watch
- **Decision**: for a phone call the page joins the room as a hidden, listen-only watcher, with the existing transcript
  and result-card streams. Audio is not played (the tester's phone is usually in the same room).
- The agent session must be linked to the phone participant by identity, or it would listen to the watcher, and end
  when the page closes.

## R6. Keeping tests away from the live agent
- **Decision**: the dispatch name becomes a setting (`ORDER_AGENT_LIVEKIT_NAME`, default `order-agent`). Tests run a
  second agent and web app as `order-agent-test`.

## R7. The robot phone
- **Decision**: our own small SIP phone in Python (standard library and numpy; UDP, G.711 u-law), in `evaltools`.
  Python 3.12's `audioop` is deprecated and gone in 3.13, so u-law is done with numpy.
- **A restaurant with one possible order**: the script offers one dish whose only valid quantity is one (half chicken
  karahi at 1450: two is over the 3000 budget). The total is then known in advance (1850), so no language model is
  needed to play the restaurant.
- **Rejected**: baresip, SIPp, pjsua (extra system packages, no Windows parity, awkward to script speech turns).
- It needs a public UDP address, so it runs on the trial server, only during tests.

## Open
- **P1** LiveKit's and the agent's behaviour when the phone hangs up while the agent is speaking (tested in T017).
- **P2** Whisper's accuracy on 8 kHz phone audio: the two test sentences were right; real voices unknown (SC-007).
