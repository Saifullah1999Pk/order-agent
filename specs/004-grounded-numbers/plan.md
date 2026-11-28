# Grounded Numbers Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task by task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Model refuses any unit price, non-zero fee or tax, or quoted total that the restaurant has not said in the call, and every head (including eval text mode) delivers the restaurant's words to the controller.

**Architecture:**
- A pure, domain-free reader (`model/spoken_numbers.py`) turns a line of text into every amount it could mean.
- `OrderSession` records the amounts heard from the restaurant, and checks recorded values against them when listening is on.
- `CallController` turns listening on and feeds the restaurant's lines.
- A voice-head observer catches `RTVISendTextFrame` (eval text mode) and calls `restaurant_spoke(text)`.

**Tech Stack:** Python 3.12, `uv`, pytest, Pipecat 1.17.0 (only in `heads/voice`), `decimal.Decimal`.

**Spec:** `specs/004-grounded-numbers/spec.md`

## Global Constraints

- The Model imports nothing from Pipecat, LLM SDKs, web frameworks or transports (constitution I).
- Money is `Decimal`, never `float` (constitution II).
- Every code change starts with a failing test, and changing an existing test needs a stated reason (constitution III). Unit tests make no network calls.
- No LLM call in the reader or the check (spec anti-goal).
- Zero fees are not checked. Urdu or Roman Urdu words are out of scope (spec non-goals).
- Run Python via `uv run`. Anything that runs Pipecat sets `PYTHONIOENCODING=utf-8`.

## Review Focus

1. **Punctuation stuck to numbers** ("Rs.2700", "2700/-", "Rs 2700.", "1,300 each,") must still read as 2700 or 1300. *Test in Task 1.*
2. **The same value written differently** ("1300.00" vs "1300", "2.7k" vs "2700") must count as heard. *Tests in Tasks 1 and 2.*
3. **The bot's own lines never ground a value**, even if the bot says the number first. *Test in Task 3.*
4. **A correction flag must not bypass grounding** (`price_corrected=True`, `corrected=True`). *Test in Task 2.*
5. **A number heard several turns earlier still counts:** hearing is cumulative for the call. *Test in Task 2.*

---

### Task 1: Spoken-number reader

**Files:**
- Create: `order_agent/model/spoken_numbers.py`
- Test: `tests/test_spoken_numbers.py`

**Interfaces:**
- Produces: `amounts_in(text: str) -> set[Decimal]`. It returns every amount the text could mean, generously (spec decision 4). It has no restaurant knowledge.

- [ ] **Step 1: Write the failing tests.** Use a parametrized test, `test_reads(text, expected)`, which asserts `expected <= amounts_in(text)` with `Decimal` values:
  - Digits and marks:
    - `"Rs 2700"` → 2700
    - `"Rs.2700"` → 2700
    - `"2700/-"` → 2700
    - `"Rs 2,700."` → 2700
    - `"PKR 1,300 each,"` → 1300
    - `"1300.00"` → 1300
    - `"2.7k"` → 2700
  - Words:
    - `"twenty-seven hundred"` → 2700
    - `"two thousand seven hundred"` → 2700
    - `"two thousand, seven hundred and fifty rupees"` → 2750
    - `"one hundred fifty"` → 150
    - `"twenty-five lakh"` → 2500000
    - `"2.5 lakh"` → 250000
    - `"one crore"` → 10000000
    - `"three million"` → 3000000
  - Spoken prices:
    - `"twenty-seven fifty"` → 2750
    - `"one fifty"` → 150
    - `"thirteen hundred each"` → 1300
  - Real lines:
    - `"The total will be Rs 2700, including delivery which takes 45 minutes."` → {2700, 45}
    - `"chicken biryani available at Rs 1150 each and raita at Rs 250"` → {1150, 250}

  Also write:
  - `test_no_numbers`: `amounts_in("No tax and no minimum order.") == set()`
  - `test_no_float`: every element `isinstance(x, Decimal)`

- [ ] **Step 2: Run** `uv run pytest tests/test_spoken_numbers.py -q`. Expected: FAIL (module not found).
- [ ] **Step 3: Implement `amounts_in`.**
  - Two passes:
    1. Digit tokens. Strip currency marks, commas and trailing punctuation; apply `k` (×1000), `lakh`/`lac` (×100000), `crore` (×10000000) and `million` (×1000000) when they follow a number.
    2. Number-word runs. Read the standard value (units, tens, `hundred`, `thousand`, `lakh`, `crore`, `million`; skip `and` and hyphens). Also add the spoken-price reading when a run is two groups, each below 100, the first at least 1 and the second at least 10 ("twenty-seven fifty" → 27×100+50, "one fifty" → 150).
  - Return the union of everything read. Keep it a plain Python module.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `feat: spec 004 T1 domain-free spoken-number reader`

### Task 2: Grounding in the Model

**Files:**
- Modify: `order_agent/model/rules.py`: `OrderSession.__init__`, `_add_item`, `_set_price`, `_set_fees`, `_confirm_order`
- Test: `tests/test_grounded_numbers.py` (uses the `brief` fixture from `tests/conftest.py`)

**Interfaces:**
- Consumes: `amounts_in` (Task 1).
- Produces:
  - `OrderSession(brief, now, listen: bool = False)`
  - `OrderSession.hear(text: str) -> None` adds `amounts_in(text)` to the heard set, cumulatively.
  - `OrderSession.listening -> bool` (read-only property).

  With `listen=False`, behaviour is exactly as before, so no existing test changes.

- [ ] **Step 1: Write the failing tests** (session `s = OrderSession(brief, NOW, listen=True)`).

  Refusals:
  - `test_unheard_price_refused`: `s.add_item("chicken biryani", 2, Decimal("1375"))`
    - is not ok;
    - the message contains `"the restaurant has not said 1375"` and `"Ask them to repeat"`;
    - the cart is empty.
  - `test_unheard_set_price_refused`: add 2 biryani unpriced, then `set_price("chicken biryani", Decimal("1175"))` is refused the same way.
  - `test_unheard_fee_refused`: `set_fees(Decimal("200"), None)` is refused; `set_fees(Decimal("0"), Decimal("0"))` is ok (zero is not checked).
  - `test_unheard_total_refused`: hear `"The total for two chicken biryani and one raita is Rs 2700, including delivery."`; add both items unpriced; `confirm_order(Decimal("2300"), 45)` is refused with `"has not said 2300"`; `confirm_order(Decimal("2700"), 45)` is accepted. (Budget 2500 makes 2700 refuse for budget instead, so use `make_brief(budget_pkr=Decimal("3000"))` here.)

  Acceptance:
  - `test_heard_values_accepted`: hear `"biryani is Rs 1,150 each, raita Rs 250, delivery fee Rs 150, no tax"`; then add 2×1150, add 1×250 and `set_fees(150, 0)`, all ok.
  - `test_heard_written_differently`: hear `"two thousand five hundred"`; `confirm_order(Decimal("2500.00"), …)` passes the grounding check, with the cart set up so the other checks pass.
  - `test_heard_earlier_still_counts`: hear `"biryani Rs 1150"`, then hear 3 lines with no numbers; `add_item(..., 1150)` is ok.

  Bypass and defaults:
  - `test_correction_flag_does_not_bypass`: `add_item(..., Decimal("1000"), price_corrected=True)` with 1000 unheard is refused.
  - `test_listening_off_by_default`: `OrderSession(brief, NOW).add_item("chicken biryani", 2, Decimal("1100")).ok`.

  Replays (spec "Evidence"):
  - `test_replay_162239_total_2300`: hear `"We have chicken biryani available at Rs 1150 each and raita at Rs 250. Your total will be Rs 2700, including delivery which takes 45 minutes."`; add 2×1150; `confirm_order(Decimal("2300"), 45, [("chicken biryani", 2)])` is refused, and `state == "open"`.
  - `test_replay_181447_price_1175_total_2500`:
  - Hear `"We have two chicken biryanis and one raita available. The total for your order will be Rs 2900, including delivery."` and `"The delivery fee is Rs 150, and there is no minimum order. The total of Rs 2900 includes the delivery fee and the price of two chicken biryanis (Rs 2600) plus one raita (Rs 150)."`
  - Add 2 biryani unpriced.
  - `set_price("chicken biryani", Decimal("1175"))` is refused with `"has not said 1175"`.
  - `confirm_order(Decimal("2500"), 45, [("chicken biryani", 2)])` is refused with `"has not said 2500"`.
- `test_replay_155954_price_1375`: hear `"The price for two chicken biryani is Rs 2750, and one raita is Rs 150."`; `add_item("chicken biryani", 2, Decimal("1375"))` is refused with `"has not said 1375"` (not a budget reason).

- [ ] **Step 2: Run** `uv run pytest tests/test_grounded_numbers.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - Add `self._listen = listen` and `self._heard: set[Decimal] = set()`.
  - Add a private `_ungrounded(self, value: Decimal, what: str) -> ToolResult | None`. It returns `None` when not listening, when `value == 0`, or when `value in self._heard`. Otherwise it returns a refusal: `f"Refused: the restaurant has not said {_fmt(value)}. Do not work out prices or totals yourself. Ask them to repeat the {what}, then record exactly what they say."`
  - Call it right after input validation and before the price lock and budget checks (spec decision 6), with `what` set to:
    - `_add_item`, when a price is given: `"price"`;
    - `_set_price`: `"price"`;
    - `_set_fees`, for each given value: `"delivery fee"` / `"tax"`;
    - `_confirm_order`, for `quoted`: `"total"`.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass. The new tests plus every existing test, unchanged.
- [ ] **Step 5: Commit** `feat: spec 004 T2 Model refuses numbers the restaurant has not said`

### Task 3: Controller listens

**Files:**
- Modify: `order_agent/controller/session.py`: `CallController.__init__` (line 58) and `add_line` (line 87)
- Test: `tests/test_controller_grounding.py`

**Interfaces:**
- Consumes: `OrderSession(…, listen=True)`, `OrderSession.hear` (Task 2).
- Produces: `CallController.session.listening is True`; `add_line("restaurant", text)` feeds `session.hear(text)`; `add_line("agent", …)` does not.

- [ ] **Step 1: Write the failing tests.**
  - `test_controller_turns_listening_on`: `CallController(brief).session.listening`
  - `test_restaurant_line_grounds_a_price`: `c.add_line("restaurant", "biryani is Rs 1150 each")`; then dispatch `add_item` with `unit_price_pkr: 1150` through the controller's tool path (as `tests/test_controller_tools.py` does). It is ok.
  - `test_restaurant_spoke_with_text_grounds`: `c.restaurant_spoke("raita is Rs 250")`, then `add_item` for raita at 250 is ok.
  - `test_agent_line_does_not_ground`: `c.add_line("agent", "is it Rs 1375 each?")`, then `add_item(…, 1375)` is refused.
- [ ] **Step 2: Run** `uv run pytest tests/test_controller_grounding.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** In `__init__`, create `OrderSession(brief, now, listen=True)`. In `add_line`, after appending, call `self.session.hear(text)` when `role == "restaurant"`.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass. If an existing controller test now fails because it records an unheard price, add the matching `add_line("restaurant", …)` to that test and state the reason in the commit message.
- [ ] **Step 5: Commit** `feat: spec 004 T3 controller listens to the restaurant`

### Task 4: Voice head hears eval text turns (G1)

**Files:**
- Create: `order_agent/heads/voice/listener.py`
- Modify: `order_agent/heads/voice/pipeline.py`, the `PipelineWorker(...)` call (lines 99–104)
- Test: `tests/test_voice_listener.py`

**Interfaces:**
- Consumes: `CallController.restaurant_spoke(text: str | None)`, which already exists and calls `add_line`.
- Produces: `RestaurantTextObserver(controller)`, a `pipecat.observers.base_observer.BaseObserver` constructed with `observe_every_push=False`.
  - `async on_push_frame(data: FramePushed)` calls `controller.restaurant_spoke(frame.text)` for an `RTVISendTextFrame` (from `pipecat.processors.frameworks.rtvi`).
  - It skips a broadcast copy whose `direction` is not downstream, as `pipecat/evals/conversation_observer.py` does.

- [ ] **Step 1: Write the failing tests.** Use a fake controller that records calls, as in `tests/test_voice_bridge.py`, and build `FramePushed(source=None, destination=None, frame=RTVISendTextFrame(msg_id="1", text="Rs 2700"), direction=FrameDirection.DOWNSTREAM, timestamp=0)`.
  - `test_send_text_reaches_controller`: the log is `[("restaurant_spoke", "Rs 2700")]`.
  - `test_other_frames_ignored`: a `TextFrame("hi")` gives an empty log.
  - `test_pipeline_attaches_listener`: `inspect.getsource(pipeline.run_bot)` contains `observers=[RestaurantTextObserver(controller)]`.
- [ ] **Step 2: Run** `uv run pytest tests/test_voice_listener.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** the observer, and pass `observers=[RestaurantTextObserver(controller)]` to `PipelineWorker`.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** `feat: spec 004 T4 voice head hears eval text turns (G1)`

### Task 5: Docs and live verification

**Files:**
- Modify:
  - `README.md`: unit test count; module map rows for `model/spoken_numbers.py` and `heads/voice/listener.py`; the known limits from spec 004
  - `specs/004-grounded-numbers/spec.md`: status and live results
  - `specs/004-grounded-numbers/tasks.md`

- [ ] **Step 1:** Update the README count and module map. Run `uv run pytest -q tests/test_readme_architecture.py`. Expected: PASS.
- [ ] **Step 2: Live, local judge.** Run `PYTHONIOENCODING=utf-8 uv run python run_suite.py --only <s> --attempts 1 --judge evals/judge-ollama.yaml` for price_over_budget, price_drop_optional, happy_path, minimum_reachable and sold_out_substitute. Ollama must be running.
  - Expected: each report's `transcript` has restaurant lines (G1).
  - Read each call by hand. Count wrong refusals (a "has not said" refusal for a number the restaurant did say) and any good scenario that now ends `not_ordered` (anti-goal).
- [ ] **Step 3:** Record the results honestly in the spec, including wrong refusals.
- [ ] **Step 4:** Scan the staged diff for `gsk_`, `AIza`, `org_[A-Za-z0-9]{16,}`, `AppData`. Then commit `docs: spec 004 live results`.
