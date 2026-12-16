# Data Model: LiveKit Voice Core with Pluggable Jobs

All types below are framework-free Python (controller, jobs, model, heads/shared) unless marked as a head type.
Money stays `Decimal`. Existing types keep their shape; only the additions and moves are described.

## Job (protocol, `controller/job.py`)

What a call is for. Implemented by `RestaurantOrderJob` (Stage 1) and `HelpLineJob` (Stage 2).

| Member | Type | Rule |
|---|---|---|
| `job_id` | `str` | registry key, e.g. `restaurant_order`, `help_line` |
| `role` | `Literal["calling", "answering"]` | calling: the agent works toward a goal and ends the call itself; answering: the caller asks, the caller ends |
| `opening` | `Opening \| None` | `Opening(wait_secs, text)`: if nobody speaks within `wait_secs` after the channel opens, inject `text`. Restaurant: 3.0 s + today's `OPENING_TEXT`. Help line: `None` (caller speaks first) |
| `instructions()` | `str` | system prompt, read at call start (restaurant: `build_system_prompt(brief)`) |
| `tool_specs()` | `tuple[ToolSpec, ...]` | LLM-visible tools; may change during the call (menu mode adds `plan_order`) |
| `dispatch(tool, args)` | `async -> ToolOutcome` | validates in code, never raises; a successful ending sets `ToolOutcome.end` |
| `nudge_text()` | `str` | text injected after an empty agent turn |
| `heard(text)` / `said(text)` | `None` | feed the caller's lines and each spoken agent sentence to job state |
| `said(text, spoken=)` | `None` | batch 2 form of `said`; no-op default. Called twice per turn: once with the whole turn (`spoken=False`), then once per spoken sentence (`spoken=True`). LiveKit (2026-12-14): always `spoken=False`, and only what was played |
| `speaking(text)` | `None` | LiveKit: a sentence is about to be spoken and may still be cut off; no-op default. No fact the caller must have heard comes from it |
| `caller_turn_started()` | `None` | no-op default; the caller started a turn |
| `llm_turn_started()` | `None` | no-op default; the agent's generation started |
| `bind(end_after_line)` | `None` | no-op default; gives the job the callback that ends the call after a line is spoken |
| `spoken_text(sentence)` | `str` | per-job spoken-text hook after the generic filter; `""` drops the sentence |
| `once_lines()` | `tuple[OnceLine, ...]` | exact lines spoken at most once; each may end the call (restaurant goodbye lines) |
| `acknowledgement(tools, call_over)` / `after_acknowledgement(text)` | `str \| None` / `str` | optional "Okay." policy (restaurant only; default: none) |
| `stt_hint()` | `str \| None` | local Whisper prompt (restaurant: today's `stt_hint`) |
| `build_report(outcome, reason, transcript, started_at, ended_at)` | `JobReport` | pydantic model written as JSON by the session |
| `summary(report)` | `str \| None` | the report's one-paragraph text summary; default `None` = the call report's standard `summarise` (restaurant). Help line: its own (Stage 2, T075b) |
| `dropped_reason()` | `str` | reason for a `call_dropped` report (restaurant: today's text incl. confirmed total) |
| `unavailable_line` | `str` | fixed line spoken (no LLM) when the LLM fails for good mid-call |
| `result_message(report)` | `dict` | page card, see contracts/page-agent-messages.md |

Jobs subclass `Job`: `CallSession` calls the optional members above (`said`, `caller_turn_started`, `llm_turn_started`, `bind`) on every job, so the base class supplies the no-op defaults.

Validation: a job and the registry never import a framework, a head (incl. `heads/shared`) or `config`; every tool call is checked by its own code
(Principle II). Adding a job = a new package under `jobs/` + one registry entry; no edit to `controller/`, heads or
pages (SC-004).

### OnceLine
`OnceLine(text: str, on_said: Callable[[], bool] | None)`. Matched sentence by sentence (as today). `on_said`
returns `False` when ignored (the line may be said again), as `SpokenTextGuard` does now.

### Opening
`Opening(wait_secs: float, text: str)`.

## JobDescriptor and page data (`jobs/registry.py`)

| Field | Type | Rule |
|---|---|---|
| `job_id`, `title` | `str` | shown in the page's job picker |
| `page_data(now)` | `dict` | pre-call data, schema in contracts/page-data.md (restaurant: `restaurant_for_page`, moved to `jobs/restaurant_order/page.py`) |
| `parse_request(body, now)` | `CallRequest` | `ValueError` with a plain message when invalid (restaurant: today's `menu_request`, moved to `jobs/restaurant_order/request.py`) |
| `create(request, now, settings_view)` | `Job` | builds the job for one call |

`CallRequest`: `{job_id: str, choice_id: str, fields: dict}`. Restaurant: `choice_id` = restaurant id, `fields` =
`GoalInput`. Help line: `choice_id` = restaurant id, no fields.

## CallSession (`controller/session.py`)

One live call: links a job, the channel hooks, the transcript and timing. Generic successor of `CallController`.

| Field | Meaning |
|---|---|
| `job` | the `Job` |
| `transcript: list[TranscriptLine]` | roles stay `agent` / `restaurant` in the restaurant report; the help line maps `restaurant` → caller |
| `started_at`, `report`, `report_path` | as today |
| `finished` | `report_path is not None` |

State transitions:

```text
created --attach_hooks--> ready --channel_opened--> open
open --(opening fires | caller speaks)--> in_call
in_call --(tool end | once-line end)--> finishing --report written--> finished --hangup--> closed
any --(drop: channel closed / idle / LLM unavailable)--> finished (outcome call_dropped)
```

Rules kept from today: the report is written once even under concurrent ends; timers are cancelled before hangup;
on a successful end the LLM reply is sent first, then the report, then hangup, each attempted even if one fails.

`CallController` (`jobs/restaurant_order/call.py`) = `CallSession(RestaurantOrderJob(brief))` with today's public
API (`session`, `brief`, `instructions`, `perform`, `restaurant_spoke`, `*_goodbye_said`, ...).

## ToolSpec / ToolOutcome (`controller/`)

`ToolSpec` unchanged. `ToolOutcome(ok, message, run_llm=True, ended=False, end: tuple[outcome, reason] | None = None)`:
`end` lets a job end the call with its own outcome vocabulary (restaurant `ordered`/`not_ordered`, help line
`answered`).

## Join pass and call reservation (`heads/livekit/web.py`)

| Entity | Fields | Rules |
|---|---|---|
| JoinPass | `url`, `token` (JWT), `room`, `call_id` | identity `caller-<uuid>`, one room, TTL 60 s, `can_publish_data=False` |
| CallReservation | `call_id`, `room`, `job_id`, `state`, `reserved_at`, `started_at` | holds `CALL_SLOT` |

```text
idle --pass issued (slot acquired)--> reserved
reserved --call-start (matching call_id)--> active
reserved --20 s without call-start--> idle (slot released, room deleted)
active --call-end | two empty room checks in a row (60 s apart, from 60 s) | 30 min after call-start--> idle (room deleted, then slot released)
```

## HelpLineReport (`jobs/help_line/report.py`, Stage 2)

`outcome: Literal["answered", "call_dropped"]` (`answered`: the caller said goodbye and the agent closed with `end_call`;
`call_dropped`: the caller hung up first, lookups kept; spec FR-004), `reason`, `restaurant_id`, `lookups: list[Lookup]`,
`blocked_sentences: list[str]`, `transcript`, `started_at`, `ended_at`.
`Lookup(query: str, found: bool, item: str | None, price_pkr: Decimal | None, at: datetime, unknown: str | None = None)`; `unknown` is a quality the menu file does not state ("spicy").
"Questions asked" = `lookups` + transcript (spec Decision 4). Pure lookup logic lives in `model/menu_lookup.py`.

## TurnLatency and StackComparisonReport (Stage 3)

`TurnLatency(stack, call, e2e_s, eou_s, stt_s, llm_ttft_s, tts_ttfb_s)` parsed from bot logs
(`Turn latency:` / `Turn latency part:` lines, both stacks). `StackComparisonReport`: per stack and stage the median
and worst, turn count, and each call's outcome and confirmed total; written as markdown under `evals/results/`.
