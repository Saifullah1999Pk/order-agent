# Implementation Plan: Talk to Order (Pizza Demo)

**Branch**: `feat/talk-to-order` (on top of PR #19, `docs/talk-to-order`) | **Date**: 2026-12-25 | **Spec**: [spec.md](spec.md), [widget.md](widget.md)

## Summary

Stages 0 to 2 of the [widget roadmap](widget.md#roadmap), for a demo on Monday 2026-12-28. Awais: "the code matters
more than the demo"; each stage is finished, tested and committed before the next, so the repo is in good shape
wherever the work stops.

- **Stage 0, ordering by text.** A vertical package loader, the `catalog` and `ordering` capabilities, a
  `talk_to_order` job that combines them, and a fake connector. Tested by text, with no speech or network (FR-014).
- **Stage 1, demo page.** A made-up pizza shop page with its own cart, served by our web app, whose `onOrder` adds an
  order to the cart, looks up its own prices and ignores a repeated order id. A button sends a made-up order.
- **Stage 2, voice widget.** `widget.js`: a "Talk to order" button that starts a LiveKit call of the job, shows the
  live text, and answers the agent's order through `onOrder`. The agent's connector asks the page by LiveKit RPC.
- **Then deploy** to the trial server, with Saif's OK.

Pipecat gets no part of it: new features go into the LiveKit version (README). Stages 3 to 6 are not in this plan.

## Technical Context

Python 3.12, `livekit-agents` 1.9.1 and the vendored `livekit-client` 2.26.3 (both have RPC). PyYAML and pydantic are
already used. **No new dependency.** Windows 11 for development, Ubuntu on the trial server.

## Constitution Check

| Principle | Result |
|---|---|
| I Headless MVC | PASS: the package files are read in `model/`; capabilities are a new inner layer under `jobs/` that imports only `model/` and `controller/`'s plain types; the RPC connector lives in `heads/livekit/`. `tests/architecture.py` gets the new layer (FR-011). |
| II The LLM talks, code decides | PASS: the order changes only through tools; every `enforced` policy is checked in code with a test (FR-002), and the job refuses to start if one is not (FR-013); money is `Decimal` (FR-004). |
| III Test-first | PASS: each task starts with failing tests; the connector and the clock are fakes; no network. |
| IV Evidence over judgement | PASS: SC-001 is measured on scripted orders and written down with the transcripts; no judge. |
| V Free, safe, honest | PASS: the same free Gemini and LiveKit; the menu is made up; no secret in the page (FR-007). |

## Design

**Vertical package (`model/vertical.py`).** pydantic models for `vertical.yaml`, `menu.yaml` and `policies.yaml`, and
`load_vertical(dir) -> Vertical`. Each item has an id, a name, other words (`also`), a description, and either sizes
with prices or one price; prices are `Decimal`. A mistake (unknown capability, a duplicate id, an item with both sizes
and a price, a bad time) stops loading with a message that names the file and the field (FR-009). Opening hours are
read in the shop's own time zone (FR-017); a closing time earlier than the opening time means the next day.

**Capabilities (`jobs/capabilities/`).** The protocol from the spec (`name`, `enforces`, `instructions`,
`tool_specs`, `dispatch`, `heard`, `said`), plus `ConfirmedOrder`, `SubmitResult` and `OrderConnector`:
- `catalog.py`: `find_item(query)`: an item by name, `also` word or id (the existing matching rules), or a section
  by name. It gives the description, sizes and prices, and says plainly when nothing matches. Enforces nothing.
- `ordering.py`: the order and its states (Open, Read back, Sending, Added, Unknown). `set_item(item, size, quantity)`,
  `read_back()`, `submit_order()`. It enforces `menu-only`, `size-needed`, `quantity-limit`, `read-back-first`,
  `clear-yes`, `send-once`, `tell-the-truth-about-the-cart` and `no-answer-is-not-success`. The read-back counts as
  heard only when `said()` brings its exact total (on LiveKit `said` gets only what was played, so a cut-off read-back
  is not heard). A clear yes is a caller line after the read-back that the yes rules accept (as `heard()` brings it);
  "hmm, maybe" is not one.

**The job (`jobs/talk_to_order/`).** Combines the capabilities `vertical.yaml` lists (FR-016) and adds the whole-call
rules: `menu-prices` (the help line's price guard, fed with the catalogue's amounts and any total the order gave),
`no-discounts` (no tool gives one), `open-hours` (no tool runs while closed; the agent says when it opens) and
`call-limit`. Its instructions are the guidance rules plus each capability's instructions. At start it checks that
every `enforced` id is checked by the job or a capability, and refuses to start if not (FR-013). Its report
(FR-018): the final order, its state, the website's answer and the refused tool calls.

**Call limit.** A new optional job member `max_call_secs` (default None). The session starts one timer at the
channel's opening; when it fires, the job's wrap-up line is said and the call ends (outcome `time_limit`), with
nothing sent. Generic, so other jobs may use it later.

**Registry.** A `talk_to_order` descriptor: the choices are the packages under `verticals/`, the page shows the menu,
and `create` passes the connector from the settings view (as `reach_person` today).

**The connector on LiveKit (`heads/livekit/cart.py`).** `submit(order)` calls the page's RPC method
`order-agent.add_to_cart` on the caller's participant, with the order as JSON (spec "What the website receives") and a
10 s response timeout. `added` and `failed` come from the page's answer; a timeout, an error or a page that has left is
`unknown` (FR-015). The join pass for this job allows data so the page can answer; other jobs keep their passes as
they are.

**Demo page and widget (`heads/livekit/page/shop/`).** Served by the web app at `/shop/demo_pizza`. Plain HTML and JS
like the existing page, no build step. The shop page shows the menu, keeps its cart in the browser, looks up its own
prices, and ignores a repeated order id. `widget.js` defines `TalkToOrder.start({shop, onOrder})`; it has no pizza text
and no key (FR-007). Other sites (stage 4) are not allowed yet: the web app still refuses other origins.

## Testing

- Unit: the loader (each mistake), each capability's tools and refusals, the order's states, the yes rules, the
  spoken-price guard on read-backs, the job's policy check (FR-013), the call limit with a fake clock, the registry, the
  RPC connector with a fake participant (added, failed, timeout, left), the join pass's data permission, the
  architecture rule (FR-011), and a second made-up shop that sells something else, with only its package (SC-005).
- Scripted text orders through LiveKit text mode with the real LLM (Gemini, a few requests each): 10 orders from the
  spec's scenarios for SC-001 and SC-002. Run with Saif's OK.
- Live: the voice widget on the demo page, by Saif in a browser (stage 2's check), then on the server after the deploy.
- No `run_suite.py` run (Ollama): the existing jobs do not change (FR-010).

## Review focus

1. A yes that is not a yes: "yes, but no fries", "yes please wait", a yes before the read-back has finished.
2. The website that answers late, twice, or after the customer has hung up.
3. A total spoken by the LLM that differs from the read-back's.
4. A shop that closes after midnight, and a call that starts just before closing.
5. `widget.js` on the page when the microphone is refused or the call cannot start.
