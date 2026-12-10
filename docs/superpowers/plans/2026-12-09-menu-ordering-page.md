# Menu Ordering and a Simple Call Page Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Pick a named restaurant on a simple page, see its sample menu, give the agent an editable goal, and
have the agent ask what the restaurant has, plan an order from what it heard, and place it under today's checks.

**Architecture:** Restaurants are YAML files loaded by the model layer. `OrderBrief` gains a menu mode (`goal`
instead of `wanted`). A new `plan_order` tool, checked by a pure `HeardMenu` + plan checker in the model layer,
turns what was heard into the brief's `wanted` list, after which today's rules run unchanged. The voice head
builds a per-call brief from the `/start` body, serves a plain HTML page at `/`, allows one call at a time, and
sends the call result to the page.

**Tech Stack:** Python 3.12, Pipecat 1.17 (runner, SmallWebRTC, RTVI), FastAPI, pydantic, pytest; plain
HTML/CSS/JS with `@pipecat-ai/client-js` ~1.16 and its SmallWebRTC transport loaded from a CDN (no build step).

**Spec:** `docs/superpowers/specs/2026-12-09-menu-ordering-page-design.md`

## Global Constraints

- Free services only; one LLM per call, no extra LLM calls per turn. Groq is for testing only, never the agent.
- `order_agent/model` and `order_agent/controller` import no Pipecat or FastAPI (`tests/test_architecture.py`).
- Never open, print or commit `.env`. Synthetic data only.
- Fixed sample customer for page calls: name "Ali Raza", callback "0300-0000000", address "House 12, Street 4,
  F-7/2, Islamabad" (the values in `briefs/example.yaml`).
- Page text, verbatim: menu label "Sample menu, not the restaurant's real menu or prices"; busy message
  "Someone is on a call right now, try again in a minute"; menu panel heading "For the person playing the restaurant".
- `plan_order` quantity: 1 <= quantity <= 10 per item.
- Page calls use `call_time` = now in `Asia/Karachi` (server clock is UTC), stored naive like today's briefs.
- The agent never sees a restaurant file's menu; only the human playing staff (page) and Whisper hints do.
- English only. The developer page stays at `/client/`. The 11 existing scenarios and their briefs stay unchanged.
- Run tests with `uv run pytest -q` from `order-agent/`. Commits end with
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`; do not override `user.email`.

## Review Focus

1. A goal field with HTML or a script in it, or a restaurant line with `<b>`: the page shows it as plain text
   (bubbles and cards use `textContent`, never `innerHTML`). Test in Task 8.
2. The person playing staff hangs up mid-call, or the bot crashes: the one-call slot is released, and the next
   Call works. Test in Task 7.
3. The agent plans a shortened name ("chicken tikka") for what the restaurant said ("chicken tikka boti"): the
   plan is refused with "use the name as the restaurant said it", so later read-back matching stays exact. Test in Task 3.
4. An avoid word inside a menu item name ("beef" in "beef seekh kabab", any case, plural): the plan is refused
   naming the avoid rule. Test in Task 4.
5. The restaurant reads the whole menu in one long line, with prices in words ("nine hundred"): every item in
   it counts as heard, and its prices count as heard amounts. Test in Task 3.

---

### Task 1: Restaurant files and loader

**Files:**
- Create: `order_agent/model/restaurant.py`, `restaurants/bundu_khan.yaml`, `restaurants/crumble.yaml`
- Test: `tests/test_restaurant.py`

**Interfaces:**
- Produces:
  - `class MenuItem(BaseModel): name: str; price_pkr: Decimal (gt 0)`
  - `class MenuSection(BaseModel): name: str; items: list[MenuItem] (min 1)`
  - `class GoalInput(BaseModel): what: str (stripped, 1..300 chars); budget_pkr: Decimal (gt 0, le 100000);
    avoid: list[str] (max 10, each stripped 1..40 chars, empties dropped); deliver_by: time` (same YAML
    sexagesimal handling as `OrderBrief.deliver_by`; reuse it, don't copy it)
  - `class Restaurant(BaseModel): id: str; name: str; cuisine: str; sample: bool = True; menu: list[MenuSection];
    delivery_fee_pkr: Decimal; tax_pkr: Decimal; minimum_order_pkr: Decimal; delivery_minutes: int; goal: GoalInput`
    and `def item_names(self) -> list[str]`
  - `def load_restaurant(path: Path) -> Restaurant` (id = file stem; stem must match `^[a-z0-9_]+$`)
  - `def list_restaurants(folder: Path = Path("restaurants")) -> list[Restaurant]` (sorted by name; a broken
    file raises with the file name in the message)

- [ ] **Step 1: Write the failing tests** in `tests/test_restaurant.py`:
  `test_both_sample_restaurants_load` (ids `{"bundu_khan", "crumble"}`, every price > 0, `sample` true),
  `test_item_names_flatten_sections`, `test_goal_rejects_zero_budget` (budget 0 -> ValidationError),
  `test_goal_rejects_long_what` (301 chars), `test_goal_drops_blank_avoid_entries` (`["beef", " "]` -> `["beef"]`),
  `test_goal_reads_unquoted_yaml_time` (`deliver_by: 21:30` unquoted -> `time(21, 30)`),
  `test_bad_file_names_the_file` (a temp folder with a broken YAML -> error message contains its file name),
  `test_bad_id_refused` (`Bad-Name.yaml` refused).
- [ ] **Step 2: Run** `uv run pytest tests/test_restaurant.py -q` — expect FAIL (module missing).
- [ ] **Step 3: Implement** `order_agent/model/restaurant.py` and write the two YAML files. Bundu Khan: BBQ /
  karahi / breads / drinks style, 10-14 items; goal what "Dinner for 2, something spicy", budget 3000, avoid
  `[beef]`, deliver_by "22:00". Crumble: cookies / brownies / shakes style, 8-12 items; goal what "A box of 4
  cookies and 2 shakes", budget 2500, avoid `[]`, deliver_by "22:00". Invented items and prices, Rs, plausible.
  Each restaurant needs at least one avoidable item (Bundu Khan: a beef item) and one pair of similar names
  (e.g. "chicken tikka" and "chicken tikka boti") so Tasks 3, 4 and 9 can use them.
- [ ] **Step 4: Run** the tests — expect PASS; run `uv run pytest -q tests/test_architecture.py` — PASS.
- [ ] **Step 5: Commit** `feat: restaurant files and loader`.

### Task 2: The brief's two modes

**Files:**
- Modify: `order_agent/model/brief.py`, `order_agent/model/restaurant.py`, `order_agent/heads/http_api/app.py`
- Test: `tests/test_brief.py`, `tests/test_restaurant.py`, `tests/test_http_head.py`

**Interfaces:**
- Consumes: `Restaurant`, `GoalInput` (Task 1).
- Produces:
  - `OrderBrief.wanted: list[WantedLine] = []`, new `goal: str = ""`, new `restaurant: str = ""`; validator:
    exactly one of non-empty `wanted` / non-empty `goal`; property `menu_mode: bool` (= `bool(goal)`).
  - `SAMPLE_CUSTOMER: dict` (the three fixed details) and
    `def brief_from_restaurant(restaurant: Restaurant, goal: GoalInput, now: datetime) -> OrderBrief` in
    `restaurant.py`: `goal=goal.what`, `restaurant=restaurant.name`, `budget_pkr`, `deliver_by`,
    `never={a: [a] for a in goal.avoid}`, `call_time=now`, `wanted=[]`, `notes=""`.

- [ ] **Step 1: Write the failing tests:** `test_menu_mode_brief_valid` (goal, no wanted -> `menu_mode` true),
  `test_brief_needs_wanted_or_goal` (neither -> ValidationError), `test_brief_refuses_both`,
  `test_existing_briefs_still_load` (every `evals/briefs/*.yaml` and `briefs/example.yaml` loads, `menu_mode`
  false), `test_brief_from_restaurant` (Bundu Khan + its goal -> fields above, sample customer values),
  `test_http_rejects_menu_mode` (POST a menu-mode brief to the HTTP head -> 422 whose message says menu-mode
  briefs are voice-only for now).
- [ ] **Step 2: Run** them — expect FAIL.
- [ ] **Step 3: Implement.** In the HTTP head, refuse `brief.menu_mode` through the existing `InvalidRequest` path.
- [ ] **Step 4: Run** `uv run pytest -q` (whole suite: `wanted` lost its `min_length`; anything that assumed it
  must still pass) — expect PASS.
- [ ] **Step 5: Commit** `feat: brief menu mode (goal instead of a fixed list)`.

### Task 3: HeardMenu — which items are on the menu as heard

**Files:**
- Create: `order_agent/model/planning.py`
- Test: `tests/test_planning_heard.py`

**Interfaces:**
- Consumes: `normalise` (`model/matching.py`), `amounts_in` (`model/spoken_numbers.py`), `mentions_unavailable`
  (`model/rules.py`; if importing it creates a cycle, move it to `matching.py` and re-export from `rules.py`).
- Produces: `class HeardMenu` with `restaurant_said(text: str) -> None`, `agent_said(text: str) -> None`, and
  `check(name: str) -> str | None` (None = on the menu as heard; otherwise the refusal reason).

Rules for `check(name)`:
- Heard directly: `normalise(name)` equals the normalised words of a contiguous run of words in some restaurant
  line (so "chicken tikka" is found in "we have chicken tikka boti and naan" only as a run, see next rule).
- Shortened name: if the run is immediately followed in that line by more words of a longer item the
  restaurant said in the same line separated by a comma/"and" boundary (e.g. "chicken tikka" + "boti"), refuse
  with "Use the name as the restaurant said it: 'chicken tikka boti'." Use punctuation and " and " as item
  boundaries when splitting a restaurant line into said names.
- Affirmed: the agent's line named it (same contiguous-run match on the agent line) and the next restaurant
  line starts with yes / yeah / ji / haan / sure / we do / available, or contains an amount (`amounts_in`), and
  does not `mentions_unavailable`.
- Otherwise refuse: "'{name}' has not been offered by the restaurant. Ask what they have first."

- [ ] **Step 1: Write the failing tests:** `test_named_in_long_menu_line` (one line with 6 items and prices in
  words: each item passes), `test_category_is_not_an_item` ("we have BBQ" -> "bbq platter" refused),
  `test_shortened_name_refused` (said "chicken tikka boti, seekh kabab and naan" -> "chicken tikka" refused
  with the full name in the reason; "chicken tikka boti" passes), `test_affirmed_by_yes`
  ("Do you have chicken karahi?" / "Yes, nine hundred" -> passes), `test_affirmed_by_price_only` (".. / 900 rupees"),
  `test_not_affirmed_when_sold_out` ("Do you have mutton karahi?" / "Sorry, it's finished" -> refused),
  `test_affirmation_only_counts_for_the_next_line` (yes comes two restaurant lines later -> refused),
  `test_plural_and_case_tolerated` ("Naans" said, "naan" planned -> passes).
- [ ] **Step 2: Run** `uv run pytest tests/test_planning_heard.py -q` — expect FAIL.
- [ ] **Step 3: Implement** `HeardMenu` in `planning.py`.
- [ ] **Step 4: Run** — expect PASS.
- [ ] **Step 5: Commit** `feat: HeardMenu (items on the menu as heard)`.

### Task 4: plan_order in the rules

**Files:**
- Modify: `order_agent/model/planning.py`, `order_agent/model/rules.py`
- Test: `tests/test_planning_plan.py`

**Interfaces:**
- Consumes: `HeardMenu` (Task 3), `OrderBrief.menu_mode` (Task 2).
- Produces:
  - `@dataclass(frozen=True) class PlanLine: name: str; quantity: int; unit_price_pkr: Decimal | None = None;
    optional: bool = False; substitutes: tuple[str, ...] = ()`
  - `OrderSession.plan_order(lines: list[PlanLine]) -> ToolResult` and `OrderSession.planned: bool`.
  - `OrderSession` feeds its `HeardMenu` from `hear()` and `agent_said()`.

Behaviour:
- Not menu mode -> refused ("Your order is already fixed by your brief.").
- State not open -> refused like other closed-state tools.
- Each line: quantity 1..10; name and every substitute pass `HeardMenu.check`; no avoid hit (same keyword
  matching as `add_item`'s `never` check, rules.py ~668: reuse it, don't copy it); given prices must be heard
  amounts (same check as `add_item`). Empty plan refused. Duplicate names refused.
- Budget: if every non-optional line has a price, their sum must be <= budget, else refused with the sum and
  the budget ("Plan costs Rs X before fees; your budget is Rs Y. Choose fewer or cheaper items.").
- Accepted: `self.brief = self.brief.model_copy(update={"wanted": [WantedLine(...)]})`; record given prices in
  the price lock as `add_item` would; remove cart items whose line is no longer in the plan (re-plan); message:
  "Plan accepted. Your order is now: {n x item, ...} (optional: ...). Say it to the restaurant, then add each
  item with add_item." Every refusal is recorded via `record_refusal`.
- In menu mode before a plan, `add_item`, `set_price`, `remove_item`, `confirm_order` refuse with "Make a plan
  first: ask what they have, then call plan_order." (`set_fees`, `set_minimum_order`, `end_call` still work.)

- [ ] **Step 1: Write the failing tests:** `test_plan_accepted_sets_wanted`, `test_plan_refused_outside_menu_mode`,
  `test_quantity_cap` (0 and 11 refused, 10 accepted), `test_avoid_word_in_item_name` ("Beef Seekh Kababs" with
  avoid `[beef]` -> refused naming beef), `test_unheard_price_refused`, `test_plan_over_budget_when_all_priced`,
  `test_partly_priced_plan_skips_budget`, `test_cart_tools_wait_for_plan`, `test_fees_allowed_before_plan`,
  `test_replan_drops_old_cart_items`, `test_no_replan_after_confirm`, `test_after_plan_add_item_works_as_today`
  (plan -> add_item -> set_fees -> confirm_order -> end ordered, mirroring an existing happy-path rules test).
- [ ] **Step 2: Run** `uv run pytest tests/test_planning_plan.py -q` — expect FAIL.
- [ ] **Step 3: Implement** (plan checks as a pure function in `planning.py`; `OrderSession.plan_order` thin).
- [ ] **Step 4: Run** `uv run pytest -q` — expect PASS (existing rules tests untouched).
- [ ] **Step 5: Commit** `feat: plan_order turns what was heard into the order`.

### Task 5: Tool, prompt and controller for menu mode

**Files:**
- Modify: `order_agent/controller/toolspecs.py`, `order_agent/controller/tools.py`,
  `order_agent/controller/prompt.py`, `order_agent/controller/session.py`, `order_agent/heads/voice/tools.py` (if it filters specs)
- Test: `tests/test_controller_toolspecs.py`, `tests/test_controller_tools.py`, `tests/test_prompt.py`, `tests/test_controller_session.py`

**Interfaces:**
- Consumes: `PlanLine`, `OrderSession.plan_order` (Task 4).
- Produces: `PLAN_ORDER_SPEC: ToolSpec` (items array of `{name, quantity, unit_price_pkr?, optional?,
  substitutes?}`, required `items`); `CallController.tool_specs()` returns `TOOL_SPECS + (PLAN_ORDER_SPEC,)` in
  menu mode only; `CallController.brief` reads `self.session.brief` (so a plan is visible everywhere);
  dispatcher handler `"plan_order"`.

Prompt (menu mode only; fixed-list prompt unchanged byte for byte):
- Who: customer phoning `{brief.restaurant}` for delivery; goal text, budget, avoid list, deliver-by, address,
  callback, as today.
- New opening rules: after the greeting, say you'd like a delivery order and ask what they have that fits the
  goal (e.g. "What do you have in BBQ, and the prices?"); do not ask for the whole menu read out; do not name
  dishes they have not mentioned unless asking whether they have one.
- Then: choose items and quantities that fit the goal and budget, call `plan_order` with names exactly as the
  restaurant said them and prices only if they said them; if refused, ask or re-plan; if a planned item is
  later unavailable and no planned substitute fits, re-plan.
- After an accepted plan: the existing "How to run the call" rules apply, with "your brief" meaning the plan.
  Reuse the shared rule text; don't fork it.

- [ ] **Step 1: Write the failing tests:** `test_plan_spec_only_in_menu_mode`, `test_dispatch_plan_order`
  (raw args with string numbers -> PlanLine values), `test_dispatch_plan_bad_items` (not a list / quantity 2.5
  -> refusal, session untouched), `test_menu_prompt_mentions_goal_and_restaurant`,
  `test_menu_prompt_has_no_menu_items` (prompt for Bundu Khan contains none of `restaurant.item_names()`),
  `test_fixed_prompt_unchanged` (snapshot of today's `build_system_prompt(example brief)` equals the new output),
  `test_controller_brief_follows_plan`.
- [ ] **Step 2: Run** them — expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q` — expect PASS.
- [ ] **Step 5: Commit** `feat: plan_order tool and menu-mode prompt`.

### Task 6: Whisper hints from the restaurant's menu

**Files:**
- Modify: `order_agent/heads/voice/fast_stt.py`
- Test: `tests/test_fast_stt.py`

**Interfaces:**
- Produces: `stt_hint(brief: OrderBrief, menu_names: list[str] | None = None) -> str` (menu names when given,
  else today's brief-line names; same "Restaurant order: a, b." format); `build_stt(settings, brief,
  menu_names: list[str] | None = None)`.

- [ ] **Step 1: Write the failing tests:** `test_hint_uses_menu_names`, `test_hint_unchanged_without_menu`,
  `test_menu_brief_without_names_gives_empty_safe_hint` (menu mode, no names -> "Restaurant order." with no crash).
- [ ] **Step 2: Run** — expect FAIL. **Step 3: Implement.** **Step 4: Run** `uv run pytest -q` — PASS.
- [ ] **Step 5: Commit** `feat: Whisper hints from the restaurant's menu`.

### Task 7: Per-call brief, one call at a time, result to the page

**Files:**
- Create: `order_agent/heads/voice/call_request.py`, `order_agent/heads/voice/call_slot.py`
- Modify: `order_agent/heads/voice/pipeline.py`, `order_agent/heads/voice/hooks.py`
- Test: `tests/test_call_request.py`, `tests/test_call_slot.py`

**Interfaces:**
- Consumes: `list_restaurants`, `GoalInput`, `brief_from_restaurant` (Tasks 1-2), `build_stt(..., menu_names)` (Task 6).
- Produces:
  - `def brief_for_call(body: dict | None, settings: Settings, now: datetime) -> tuple[OrderBrief, list[str] | None]`:
    empty/None body -> today's `load_call_inputs()` brief and None (keeps `/client/` working); body
    `{"restaurant_id": str, "goal": {...GoalInput fields}}` -> menu brief + `restaurant.item_names()`; unknown
    id or invalid goal -> `ValueError` with a plain message.
  - `def karachi_now() -> datetime` (naive, Asia/Karachi).
  - `class CallSlot`: `try_acquire() -> bool`, `release() -> None`, `busy: bool`; module-level `CALL_SLOT`.
  - A FastAPI middleware (registered on `pipecat.runner.run.app` by `bot.py` at import) answering `POST /start`
    with 409 `{"error": "busy", "message": <busy text>}` while `CALL_SLOT.busy`.
  - At call end, before hang-up, the page receives an RTVI server message
    `{"type": "call_result", "outcome", "reason", "items": [{name, quantity, unit_price_pkr}], "total_pkr",
    "delivery_eta": "HH:MM" | null}` built from `controller.report`.

`run_bot`: `CALL_SLOT.try_acquire()` first; if false, log and return at once (second guard for a race). Build
the brief with `brief_for_call(runner_args.body, settings, karachi_now())`; on `ValueError`, log and return.
Release the slot in `finally`, so hang-ups, crashes and idle timeouts all free it.

- [ ] **Step 1: Write the failing tests:** `test_empty_body_uses_settings_brief`, `test_body_builds_menu_brief`
  (Bundu Khan, edited budget 2000 -> brief budget 2000, menu names returned), `test_unknown_restaurant_refused`,
  `test_bad_goal_refused` (budget -5), `test_karachi_now_is_utc_plus_5` (freeze UTC 03:00 -> 08:00),
  `test_slot_single_holder`, `test_slot_released_after_exception` (run a stub coroutine that raises inside the
  same try/finally helper `run_bot` uses -> slot free), `test_start_refused_while_busy` (TestClient on an app with
  the middleware: busy -> 409 with the exact busy text; free -> passes through),
  `test_call_result_message_from_report` (a built `CallReport` -> the dict above, Decimal as strings).
- [ ] **Step 2: Run** — expect FAIL. **Step 3: Implement.** **Step 4: Run** `uv run pytest -q` — PASS.
- [ ] **Step 5: Commit** `feat: per-call brief from the page, one call at a time, call result message`.

### Task 8: The call page

**Files:**
- Create: `order_agent/heads/voice/page/index.html`, `page/app.js`, `page/style.css`, `order_agent/heads/voice/page_routes.py`
- Modify: `bot.py` (register routes and middleware before `main()`)
- Test: `tests/test_page_routes.py`

**Interfaces:**
- Consumes: `list_restaurants` (Task 1), `/start` body shape and `call_result` message (Task 7).
- Produces: `def register_page(app: FastAPI, restaurants_dir: Path = Path("restaurants")) -> None` adding
  `GET /` (the page, registered before the runner's own `/` redirect so it wins), `GET /page/*` (static), and
  `GET /api/restaurants` -> `[{id, name, cuisine, sample, menu, delivery_fee_pkr, tax_pkr, minimum_order_pkr,
  delivery_minutes, goal}]`.

Page behaviour: restaurant cards; selected restaurant's menu under the heading "For the person playing the
restaurant" with the sample label; goal fields (what, budget Rs, avoid comma list, deliver by) pre-filled from
`goal`, client-side checked with the same limits as `GoalInput`; Call / Hang up button; `startBotAndConnect`
with `endpoint: "/start"` and `requestData: {restaurant_id, goal}`; a 409 shows the busy text; chat bubbles from
the client's user/bot transcript events (restaurant = the person, agent = the bot), text set with `textContent`
only; a result card from `call_result`; errors (mic denied, connection failed) shown in one plain line.
Responsive down to 360 px wide. No external fonts or trackers.

- [ ] **Step 1: Write the failing tests:** `test_root_serves_page` (GET `/` -> 200 HTML containing the sample
  label and busy text strings via the JS), `test_api_restaurants_lists_both`, `test_api_restaurants_has_no_extra_fields`
  (keys exactly as above), `test_page_uses_text_content_only` (`app.js` contains no `innerHTML`, `outerHTML`,
  `insertAdjacentHTML`), `test_dev_client_route_not_shadowed` (`register_page` adds nothing under `/client`).
- [ ] **Step 2: Run** — expect FAIL. **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q` — PASS. Then start the bot locally (`uv run python bot.py`), open
  `http://localhost:7860/`, make one call to each restaurant, and check the transcript bubbles and result card;
  open `/client/` and check it still works. Note what you saw in the task report.
- [ ] **Step 5: Commit** `feat: simple call page`.

### Task 9: Menu-mode eval scenarios

**Files:**
- Create: `evals/briefs/menu_bundu_khan.yaml`, `menu_crumble.yaml`, `menu_sold_out_replan.yaml`,
  `menu_over_budget.yaml`; `evals/scenarios/` files of the same names; `tests/test_menu_scenarios.py`
- Modify: `evals/expected.yaml`, `order_agent/evaltools/suite.py` (only if a check assumes non-empty `wanted`)

Scenarios (simulator persona = the restaurant's menu, fees and delivery time, written like the existing
personas, including the Totals line): `menu_bundu_khan` (happy path with the default goal),
`menu_crumble` (happy path), `menu_sold_out_replan` (Bundu Khan; the dish the goal most suits is finished ->
agent re-plans and orders), `menu_over_budget` (Bundu Khan goal with budget 1200 -> agent picks cheaper items or
ends not_ordered truthfully). Expected entries: outcome, `max_total_pkr`, `must_exclude` from the avoid list,
`menu_pkr` and `fees_pkr` from the restaurant file; `must_include` empty.

- [ ] **Step 1: Write the failing tests:** `test_menu_scenarios_match_restaurant_files` (every item and price in
  each persona's menu equals the restaurant file; fees and minutes too), `test_menu_briefs_are_menu_mode`,
  `test_expected_entries_exist`, `test_check_report_handles_empty_wanted` (a menu-mode report passes
  `check_report_full` when within the expectations).
- [ ] **Step 2: Run** — expect FAIL. **Step 3: Implement.** **Step 4: Run** `uv run pytest -q` — PASS.
- [ ] **Step 5: Commit** `test: menu-mode eval scenarios`.

### Task 10: Docs and full verification

**Files:**
- Modify: `README.md` (page, restaurants folder, adding a restaurant), `docs/` architecture notes if they list tools
- Test: `tests/test_readme_architecture.py` (keep passing)

- [ ] **Step 1:** Update the README: how to add a restaurant (copy a YAML file), what menu mode is, where the
  page and the dev page live. Run `uv run pytest -q` — PASS.
- [ ] **Step 2: Live checks (Gemini quota; ask Saif before starting):** existing live tests, then a scored run
  of all 15 scenarios. Expected: the 11 old scenarios as in run 14, the 4 new ones right by hand.
- [ ] **Step 3: Saif's live calls** on the local page: Bundu Khan default goal, Crumble default goal, one edited
  goal (e.g. avoid chicken), and the page on his phone. Fix what they find (systematic-debugging first).
- [ ] **Step 4: Commit** `docs: menu ordering and the call page`. PR to main only with Saif's OK; then re-run
  `setup.sh` on the Oracle server (it updates the code and keeps the key and login).
