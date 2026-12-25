# Tasks: Talk to Order (Pizza Demo)

Each task: write the tests, see them fail, write the code, see everything pass, commit. A task marked [LIVE] uses
Gemini or LiveKit and needs Saif's OK.

## Stage 0: ordering by text

- [x] T001 `model/vertical.py`: load and check `vertical.yaml`, `menu.yaml`, `policies.yaml`; plain errors (FR-008, FR-009, FR-017)
- [x] T002 `jobs/capabilities/base.py` (Capability, ConfirmedOrder, SubmitResult, OrderConnector) and the architecture layer (FR-011, FR-012)
- [x] T003 `jobs/capabilities/catalog.py`: `find_item` (US3)
- [x] T004 `jobs/capabilities/ordering.py`: `set_item`, `read_back`, `submit_order`, the order states, the yes rules (US1, US2, US4; FR-001, FR-004, FR-005)
- [x] T005 `jobs/talk_to_order/`: the job (instructions, routing, price guard, opening hours, policy check, report) (FR-002, FR-003, FR-013, FR-016, FR-018)
- [x] T006 Call limit: optional `max_call_secs` on a job, timed by the session (`call-limit`)
- [x] T007 Registry descriptor `talk_to_order`; a second made-up shop with only its package (SC-005)

## Stage 1: demo page

- [x] T008 Web app: `/shop/<id>` and the shop's menu for the page; the demo shop page with its cart (`onOrder`, its own prices, a repeated id adds nothing)

## Stage 2: voice widget

- [x] T009 `heads/livekit/cart.py`: the RPC connector (added, failed, unknown) and the job's join pass with data (FR-015)
- [x] T010 `widget.js`: the button, the call, the live text, `onOrder` answered by RPC (FR-007)
- [x] T011 [LIVE] 10 scripted text orders through LiveKit text mode (SC-001, SC-002), results in research.md
- [ ] T012 [LIVE] A spoken order on the demo page in a browser (stage 2's check)

## Saif's answers (2026-12-25)

- [x] T015 The demo shop open all day; no extras offer after "that's everything" (policies.yaml)
- [x] T016 Extra toppings (FR-019): `toppings` in the catalogue and `max_toppings` in the limits; `find_item` lists
  them; `set_item` takes them and checks them; prices, read-back, the price guard and the report include them; the cart
  payload carries them; the demo page shows and prices them

## Finish

- [ ] T013 README and spec status; review; PR
- [x] T014 [LIVE] Deploy to the trial server (Saif's OK)
