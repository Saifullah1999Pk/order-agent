# Feature Specification: LiveKit Voice Core with Pluggable Jobs

**Feature Branch**: `feat/livekit-core`

**Created**: 2026-12-10

**Status**: Approved by Saif 2026-12-10 ("check properly then proceed if it's good"; constitution check passed)

**Input**: User description: "Rebuild the voice layer of order-agent on the LiveKit Agents framework as a new head over the existing headless core, so the same core can later host other jobs plug-and-play: next a PakTaxFiler tax assistant where the agent answers the user (reverse role), then SIP phone calls. Mentor Awais's AI-engineer requirements drive it. Restaurant ordering is the first job."

## Background

Mentor Awais shared an AI Engineer job description (2026-12-09) and asked that Saif's work cover it. The description names a voice stack built on LiveKit: rooms, tracks, the agents framework and SIP. It also asks for streaming speech pipelines, conversational quality (latency, turn-taking, barge-in), provider swapping, tool design with guardrails and handoff, telephony, analytics, RAG, and evaluation.

Awais also wants the voice agent to be "plug and play", so it can be integrated with Saif's tax project (PakTaxFiler).

The order agent already keeps its rules, tools, prompts and reports in a core that is independent of the voice framework (constitution Principle I). This feature adds a second voice head on LiveKit, keeps the existing Pipecat head working, and turns "what the agent is for" into a pluggable job. A later tax assistant can then reuse the same core.

Decisions made with Saif on 2026-12-10:
- Approach A: LiveKit's agents framework on top of a shared core.
- The hosted media service's free tier, with a local development server as an alternative.
- Both versions stay up side by side until the new one matches the old.

## Approaches Considered

- **A. LiveKit agents framework over a shared core (chosen).** The job logic becomes a pluggable job. LiveKit's own agent session runs it. This matches the requirement ("agents framework") and Awais's plug-and-play goal, and gives LiveKit's testing tools. Cost: the most work. The current stack's tuning must be rebuilt on the new framework: clause-by-clause speech, the short acknowledgement, and the filter on spoken text.
- **B. Keep the current framework, switch only the connection to LiveKit.** This is fastest and keeps all tuning. Rejected: it doesn't use the agents framework the job description names, and the core stays tied to one framework.
- **C. A separate repository for the core from day one.** Rejected as premature. The core can move out when the tax assistant needs to import it.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Order from a restaurant on the new stack (Priority: P1)

A tester (Saif, or Awais) opens the new call page. They pick Bundu Khan or Crumble, see the sample menu, edit the goal if they like, and press Call. The agent behaves exactly as it does on the current page:
- it asks what the restaurant has, the prices, and the fees;
- it plans only with dishes and prices the restaurant said;
- it states its order once;
- it re-plans when a dish is finished or the order goes over budget;
- it confirms the right total and ends the call;
- the page shows a live transcript and a result card.

**Why this priority**: This proves the new stack can carry the existing, fully tested job with no loss of quality. Every later job depends on that.

**Independent Test**: Saif repeats his four scripted live calls on the new page: Crumble in plurals; Bundu Khan with names only and a dish running out; an edited goal; and the default goal. The scored scenario suite also runs against the new stack.

**Acceptance Scenarios**:

1. **Given** the new page with Bundu Khan selected, **When** the tester plays the restaurant using the default-goal script, **Then** the agent orders within budget, the confirmed total matches the menu prices and fees, and the result card shows the order.
2. **Given** the agent has said its order including a dish, **When** the tester says that dish is finished, **Then** the agent re-plans without that dish, says its new order once, and confirms the correct total.
3. **Given** an edited goal (avoid chicken, budget 1500), **When** the tester offers chicken and non-chicken dishes, **Then** the agent never orders chicken, stays within 1500, and meets the minimum.
4. **Given** someone is already on a call, **When** a second person presses Call, **Then** they see "Someone is on a call right now, try again in a minute".

---

### User Story 2 - Add a new job without touching the core (Priority: P2)

A developer adds a new kind of call by writing a job. The job says:
- who speaks first;
- what the agent is told (instructions);
- which tools it may use;
- what ends the call;
- what report comes out;
- what the page shows before the call.

The developer makes no change to the core, the voice head or the page code.

To prove both roles work, this feature includes a small answering-role demo job, the **restaurant help line**:
- the caller speaks first and asks about a restaurant's menu (dishes, prices, delivery fee, minimum);
- the agent answers only from that restaurant's file;
- the agent says plainly when something isn't on the menu;
- the caller ends the call;
- the page shows the restaurant's menu.

**Why this priority**: The "plug and play" requirement and the planned tax assistant both depend on a job interface that supports the agent answering, not only calling. Proving it with a small job now is cheaper than finding gaps when the tax work starts.

**Independent Test**: Start a help-line call for Bundu Khan and ask three questions: one on the menu, one with a price, and one about a dish that isn't on the menu. Each answer is correct and grounded in the file. Code review confirms the job was added without core changes.

**Acceptance Scenarios**:

1. **Given** the help-line job for Bundu Khan, **When** the caller asks "How much is the malai boti?", **Then** the agent answers with the price in the restaurant file.
2. **Given** the help-line job, **When** the caller asks about a dish that isn't on the menu, **Then** the agent says it isn't on the menu and doesn't invent a price.
3. **Given** the help-line job, **When** the caller says goodbye, **Then** the call ends and the report records the questions asked.

---

### User Story 3 - Swap speech providers and compare the two stacks (Priority: P3)

A developer switches the speech recogniser or voice to another provider by changing settings only, with no code change. They can also compare the old and new stacks on the same calls: how long the caller waits for each reply (by stage), and whether the call succeeded.

**Why this priority**: This covers the "evaluate, integrate and swap providers" requirement and gives evidence for choosing the new stack as the default.

**Independent Test**: Run the same scripted call on both stacks and get a side-by-side report of per-stage waits and outcomes. Switch the recogniser setting and confirm calls still work.

**Acceptance Scenarios**:

1. **Given** default settings, **When** a call runs on the new stack, **Then** each turn's wait is logged by stage (speech end, recognition, language model, first audio), as on the current stack.
2. **Given** the comparison is run on the same scripted calls, **When** it finishes, **Then** a report shows the median and slowest waits and the outcomes for each stack.

---

### Edge Cases

- The hosted media service or the local development server is unreachable: the page shows a plain error and the agent process logs it. No call starts.
- The agent process isn't running when someone presses Call: within about 20 seconds the page says the agent didn't join, and frees the call.
- The caller closes the tab or hangs up mid-call: the call slot is freed and a report is written with outcome "call dropped".
- The caller is silent for several seconds: the agent nudges or opens as it does today. It never talks over itself.
- The caller talks over the agent (barge-in): the agent stops speaking and listens. Its record of what it actually said stays accurate, a weakness found earlier in the project.
- The speech recogniser invents phrases from silence, such as "Thank you for watching": these are dropped, as today.
- The language model hits its free-tier limit mid-call: the call ends politely with a report. It doesn't hang.
- The free tier's monthly minutes run out: the page says the service is unavailable. Nothing paid is started.
- The join pass expires or is reused: it is refused. Passes last only for one call.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The system MUST provide a new call page for the LiveKit stack. The current page and its behaviour MUST stay unchanged and available while this feature is built.
- **FR-002**: The restaurant job on the new stack MUST use the same rules, tools, prompts and call report as the current stack, with no copied logic. All existing tests MUST stay green, and any test changed MUST state why (constitution III).
- **FR-003**: A job MUST declare:
  - who speaks first;
  - the agent's instructions;
  - the tools the agent may use, each checked by code;
  - what ends the call;
  - the report it produces;
  - the data the page shows before the call.

  The core and voice head MUST NOT contain job-specific rules.
- **FR-004**: The job interface MUST support both the calling role (agent speaks first, works toward a goal, ends the call itself) and the answering role (caller speaks first, agent answers, caller ends the call: when the caller says goodbye the agent says one closing line and ends the call with outcome "answered"; if the caller hangs up first, the report has outcome "call dropped" and still records the questions asked). This feature MUST include the restaurant help-line demo job for the answering role.
- **FR-005**: The agent MUST be able to end the call itself when the job says so: after its goodbye line, a successful order, or a refused order. The page MUST receive the call result before the call closes and show it as it does today.
- **FR-006**: By default, speech recognition and the agent's voice MUST run on free local models, as today. The language model MUST use the free-tier key already in use. Swapping the recogniser or the voice for another provider MUST need only a settings change.
- **FR-007**: Choosing between the hosted media service and a local development server MUST need only a settings change.
- **FR-008**: The server MUST allow one call at a time across both stacks and MUST show the busy message to a second caller.
- **FR-009**: Each turn's wait MUST be logged by stage on the new stack. A comparison report MUST show the old and new stacks side by side on the same scripted calls.
- **FR-010**: Secrets MUST stay in the server's environment file. The browser MUST receive only a short-lived join pass, signed by our server, for one call. The new page MUST sit behind the same login as the current page.
- **FR-011**: The scored scenarios (the 11 fixed-order and 4 menu scenarios) MUST be runnable against the restaurant job on the new stack and scored by the same checks as today.
- **FR-012**: Conversational behaviour that exists today MUST be preserved or matched on the new stack:
  - nudges after silence;
  - the opening line when no one speaks;
  - the short "Okay." while tools run;
  - dropping code-like text before speech;
  - recognising goodbye lines;
  - dropping hint echoes and phantom phrases;
  - recording only what the agent actually said when interrupted.
- **FR-013**: The job interface MUST NOT block the next two planned specs:
  - phone callers joining as call participants (SIP);
  - a job whose tools come from an external tool server (the tax assistant's MCP tools).

  The plan MUST say how each would plug in.
- **FR-014**: Only free services may be used. Anything that would cost money MUST be flagged to Saif before use.

### Key Entities *(include if feature involves data)*

- **Job**: what a call is for:
  - its role (calling or answering);
  - instructions;
  - tools;
  - end-of-call rule;
  - report;
  - page data.

  Examples: restaurant ordering, restaurant help line, and later the tax assistant.
- **Call session**: one live call. It links a job, a caller and the media room, and holds the transcript and timing.
- **Join pass**: short-lived permission for one browser to join one call's room.
- **Call report**: the outcome, the items or answers, the transcript and the timings. Its existing shape is kept for the restaurant job.
- **Stack comparison report**: per-stage waits and outcomes for the same scripted calls on each stack.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: On the new stack, the 15 scored scenarios reach the same result as on the current stack: right by hand in all 15. Simulator or quota faults are labelled as today.
- **SC-002**: Saif's four scripted live calls each finish on the new page with the correct confirmed total. The agent states its order once per plan and never orders an avoided dish.
- **SC-003**: The median wait from the caller stopping to the agent starting to speak is no more than 10% longer than on the current stack for the same scripted calls, measured by the comparison report.
- **SC-004**: The help-line demo job was added with no change to the core, the voice head or the page code. It answers three test questions correctly, including saying a dish isn't on the menu.
- **SC-005**: Switching the media service between hosted and local, and switching the speech recogniser, each needs only a settings change and a restart.
- **SC-006**: Awais can open the new page in a browser, log in, and finish a restaurant call without help.

## Decisions After Review (controller's calls, 2026-12-10)

1. **Measuring the two stacks.**
   - SC-001 (behaviour) is measured in text mode. The same simulated-restaurant persona and the same `check_report_full` checks drive the restaurant job on the new stack. Speech isn't needed to judge behaviour.
   - SC-003 (speed) is measured on the full audio path: Saif's four scripted live calls, made on both stacks, with per-stage waits logged on each.
   - Replaying recorded restaurant audio into both stacks is an optional extra, if cheap.
2. **What "core" means.** The current controller is split into two parts:
   - a generic call session: opening, nudges, tool dispatch, ending, report writing, and a per-job hook for filtering spoken text;
   - the restaurant job: its rules, tools, prompts, goodbye lines and report.

   Both heads, Pipecat and LiveKit, run jobs through the generic session. The split happens first, as its own step with zero behaviour change. It is gated by the full unit suite, the offline replay of saved calls, and a scored run on the current stack. "Current page unchanged" (FR-001) means its behaviour, not its code. The help line must run on the new stack; running it on the current stack is a bonus.
3. **Deployment is part of "done"** (SC-006): the Oracle trial server, behind the same login.
   - The existing web app serves both pages and the join-pass endpoint, and keeps the one-call slot.
   - The LiveKit agent runs as a separate service. It tells the web app when a call starts and ends through a local callback, so the slot stays correct.
   - Speech models load once per agent process. Only one call runs at a time, and the server has 4 CPUs and 16 GB.
   - The deploy scripts in `oracle-tools/` stay off GitHub, as before.
4. **The help line's answers are checked by code** (constitution II):
   - the agent looks dishes up with a menu-lookup tool;
   - a spoken-text guard blocks any price or fee that isn't in the restaurant file;
   - "questions asked" means the lookups recorded in the report, plus the transcript.

   This is why the job interface has a per-job spoken-text hook.
5. **Shipping in stages.** Each stage is its own PR, so Awais sees progress and each review stays small:
   - Stage 1: core split, LiveKit head, the restaurant job and its deploy (P1).
   - Stage 2: the help-line job (P2).
   - Stage 3: provider switching and the stack comparison (P3).

## Assumptions

- LiveKit is a named requirement in the job description, not an implementation choice made here, so the spec names it.
- Media uses LiveKit Cloud's free tier (Build plan as read on 2026-12-10: 5,000 WebRTC participant minutes a month, about 2,500 call-minutes for a self-hosted agent since each call has two participants; the 1,000 agent minutes apply only to agents hosted on LiveKit Cloud; 5 concurrent sessions; no charge). Saif creates the account after Stage 1's offline tests pass on the local development server, before live calls and the deploy. If signup asks for a card, he sets a usage alert. A local development server is used for offline tests.
- The agent process runs on our own machine, either Saif's PC or the Oracle trial server, because local speech models need a real CPU. The Oracle trial ends around 2027-01-06, and hosting will be revisited before then.
- The language model is the free-tier Gemini key, reached through LiveKit's Google plug-in. Local Whisper and Kokoro are reached through small adapters written for this feature.
- The restaurant help-line demo job is the controller's proposal, to prove the answering role cheaply before the tax assistant. It is not something Saif or Awais asked for directly.
- Out of scope, each a later spec:
  - the PakTaxFiler tax assistant;
  - SIP phone calls;
  - more than one call at a time;
  - Urdu or Arabic;
  - post-call analytics;
  - tracing tools.
- The current Pipecat page becomes secondary only after SC-001, SC-002 and SC-003 are met, and only with Saif's agreement.
