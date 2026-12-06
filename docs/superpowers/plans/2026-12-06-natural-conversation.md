# Natural conversation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When the restaurant's total is wrong, the bot says the code's total with the sum, once; the quick "Okay." is said only after something worth noting, never doubled.

**Architecture:** The rules engine (`OrderSession.confirm_order`) builds the line to say from its own sum and puts it in the refusal; the prompt allows saying a total only when a tool result gives it. The controller's `Acknowledger` decides when to acknowledge from the restaurant's lines since the agent last spoke, and drops a filler-only sentence after an acknowledgement.

**Tech Stack:** Python 3.12, pytest, Pipecat 1.17 (voice head only; no change there).

**Spec:** `docs/superpowers/specs/2026-12-06-natural-conversation-design.md`

## Global Constraints

- The speaking style is unchanged (Saif: "dont change the talking style if it can lead to a lot of complications").
- The bot may say only a total that a tool result gave it.
- Unchanged: budgets, the over-budget check, `MISMATCH_GOODBYE`, `ORDER_GOODBYE`, `OVER_BUDGET_GOODBYE`, totals-only handling (an item without a price).
- `model/` imports no Pipecat/loguru/controller (tests/architecture.py); `controller/` imports no Pipecat.
- Each commit ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`; README unit count updated when tests are added.

## Review Focus

1. A restaurant that answers the total line with the code's total: confirm must pass (no second refusal).
2. A corrected price after the line (set_price with price_corrected=true) that pushes the order over budget: the over-budget refusal, not the goodbye.
3. Tax above zero in the sum: the line names it ("tax 100").
4. A restaurant turn split into pieces (prices, then "Would you like to proceed?"): the acknowledgement still fires.
5. The read-back "two chicken biryani is correct": a quantity alone is not worth acknowledging.

---

### Task 1: The wrong-total line in confirm_order

**Files:**
- Modify: `order_agent/model/rules.py` (`_quantity_fit` at ~442, mismatch branch at ~1018-1029, `TOTAL_MISMATCH` at ~191, `_hint_at`)
- Create: `tests/test_wrong_total_line.py`
- Modify (old three-step wording → new): `tests/test_mismatch_goodbye.py`, `tests/test_review_fixes.py`, `tests/test_rules_confirm.py`, `tests/test_rules_price_lock.py`, `tests/test_run1_bot_faults.py`

**Interfaces:**
- Produces: `OrderSession._sum_line() -> str` (e.g. `"two chicken biryani at 300, raita 50 and delivery 100"`), `OrderSession._mismatch_hint(quoted: Decimal) -> str` (an extra sentence or `""`), `TOTAL_LINE_REFUSAL` message shape below. `TOTAL_MISMATCH` and the separate hint step are removed.

- [ ] **Step 1: Write the failing tests** (`tests/test_wrong_total_line.py`; session as in Saif's call: 2 x chicken biryani at 300, 1 x raita at 50, fee 100, tax 0, minimum 0, every amount heard first)

```python
LINE = "I make it 750: two chicken biryani at 300, raita 50 and delivery 100. Could you check?"

def test_a_wrong_total_gets_the_codes_total_and_the_sum(s):
    r = s.confirm_order(D("900"), 30)
    assert not r.ok and f'Say exactly: "{LINE}' in r.message

def test_the_codes_total_after_the_line_confirms(s):
    s.confirm_order(D("900"), 30); s.hear("Oh yes, 750.")
    assert s.confirm_order(D("750"), 30).ok

def test_a_corrected_price_is_resummed(s):
    s.confirm_order(D("900"), 30); s.hear("Biryani is 400 today, so 950.")
    assert s.set_price("chicken biryani", D("400"), price_corrected=True).ok
    assert s.confirm_order(D("950"), 30).ok

def test_the_same_wrong_total_after_the_line_gives_the_goodbye(s):
    s.confirm_order(D("900"), 30); s.hear("No, it is 900.")
    assert MISMATCH_GOODBYE in s.confirm_order(D("900"), 30).message

def test_a_quantity_that_explains_their_total_is_said(s):   # 800 = 750 + one more raita (2 x raita)
    assert "I only want one raita." in s.confirm_order(D("800"), 30).message

def test_tax_is_named_in_the_sum(s_with_tax_100):
    assert "and tax 100" in s_with_tax_100.confirm_order(D("900"), 30).message

def test_a_corrected_price_over_budget_is_refused_as_over_budget(s):  # Review Focus 2
    s.confirm_order(D("900"), 30); s.hear("Biryani is 1300 now, 2750 in all.")
    r = s.set_price("chicken biryani", D("1300"), price_corrected=True)
    assert not r.ok and "budget" in r.message
```

- [ ] **Step 2: Run them; expect FAIL** — `uv run pytest tests/test_wrong_total_line.py -q` (messages still say "itemise").

- [ ] **Step 3: Implement in `order_agent/model/rules.py`**
  - `_sum_line()`: items in cart order; quantity > 1 → `"{word} {name} at {price}"` (word from `_NUMBER_WORDS`, digits above 10); quantity 1 → `"{name} {price}"`; then `"delivery {fee}"` if fee > 0, `"tax {tax}"` if tax > 0; joined with `", "` and `" and "` before the last.
  - `_mismatch_hint(quoted)`: from the existing `_quantity_fit` logic: fee counted twice → `" I think the {label} was counted twice."`; one item at another quantity (count > 0) → `" I only want {word} {name}."`; anything else → `""`.
  - Mismatch branch (all priced, `quoted != total`): first time (`_mismatch_at is None`, or same restaurant turn) → set `_mismatch_at`, return
    `Refused: the restaurant's total (Rs {q}) does not match the prices and fees it gave, which add up to Rs {total}. Say exactly: "I make it {total}: {sum}. Could you check?{hint}" Then record only what they say: if they agree, confirm with Rs {total}; if they change a price, record it with set_price and price_corrected=true, then confirm again.`
    Restaurant spoke since and still different → the existing `END_MISMATCH` refusal (unchanged).
  - Delete `TOTAL_MISMATCH`, `_hint_at` and the hint-then-itemise step.

- [ ] **Step 4: Update the old tests** to the new flow: "itemise" assertions → `"I make it"`; tests that walked hint → itemise → goodbye now walk line → goodbye; imports of `TOTAL_MISMATCH` removed. Keep each test's intent (which moment it guards).

- [ ] **Step 5: Run** `uv run pytest -q` → all pass.

- [ ] **Step 6: Commit** `fix: when the restaurant's total is wrong, the bot says the code's total and the sum`

### Task 2: The prompt allows a total a tool result gives

**Files:**
- Modify: `order_agent/controller/prompt.py:38,44`
- Modify: `tests/test_prompt.py:103`

**Interfaces:** Consumes Task 1's refusal wording ("Say exactly: ...").

- [ ] **Step 1: Failing test** in `tests/test_prompt.py`:

```python
def test_the_bot_may_say_a_total_only_when_a_tool_result_gives_it(brief):
    p = build_system_prompt(brief)
    assert "Never state a total you worked out yourself; say a total only when a tool result gives it to you" in p
    assert "ask them to itemise" not in p
```

- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Edit line 44:** replace "Never state a total you worked out yourself." with the sentence above; replace the clause "if you have every item's price and the delivery fee and the restaurant's total still differs from yours, ask them to itemise it (each item with its price, then the delivery fee and tax) and record only what they say" with "if the restaurant's total differs, confirm_order's result gives you the exact line to say; say it, then record only what they say". Line 38: "tell them your order and ask them to check" stays. No other wording changes.
- [ ] **Step 4: Run** `uv run pytest -q` → pass (update the old line-103 assertion).
- [ ] **Step 5: Commit** `fix(prompt): the bot may say a total only when a tool result gives it`

### Task 3: A smarter acknowledgement

**Files:**
- Modify: `order_agent/controller/acknowledge.py`, `order_agent/controller/session.py` (`add_line`, `agent_spoke`)
- Modify: `order_agent/model/rules.py` (add public `mentions_unavailable(text: str) -> bool` wrapping `_UNAVAILABLE`)
- Modify: `tests/test_acknowledge.py`

**Interfaces:**
- Produces: `worth_acknowledging(line: str) -> bool` in `controller/acknowledge.py` (True if `amounts_in(line)` has a value >= 10, or `none_said_in(line)`, or `mentions_unavailable(line)`); `Acknowledger.heard(line: str) -> None`. `Acknowledger.acknowledgement(tools, call_over)` and `after(text)` keep their signatures.

- [ ] **Step 1: Failing tests** (add to `tests/test_acknowledge.py`; adjust the file's `_controller` helper to say a priced line):

```python
def test_no_acknowledgement_after_a_plain_question(brief, tmp_path):
    c = CallController(brief, reports_dir=tmp_path, now=NOW); c.restaurant_spoke("Hi, what would you like to order?")
    assert c.acknowledgement(["add_item"]) is None

def test_a_turn_in_pieces_is_still_acknowledged(brief, tmp_path):   # Review Focus 4
    c = CallController(brief, reports_dir=tmp_path, now=NOW)
    c.restaurant_spoke("Biryani is 300 and raita 50."); c.restaurant_spoke("Would you like to proceed?")
    assert c.acknowledgement(["set_price"]) == "Okay."

def test_a_read_back_with_only_quantities_is_not_acknowledged(brief, tmp_path):   # Review Focus 5
    c = CallController(brief, reports_dir=tmp_path, now=NOW); c.restaurant_spoke("Your two chicken biryani is correct.")
    assert c.acknowledgement(["confirm_order"]) is None

def test_no_tax_and_sold_out_are_worth_acknowledging():
    assert worth_acknowledging("No tax.") and worth_acknowledging("Biryani is finished today.")

def test_a_filler_only_sentence_after_an_acknowledgement_is_dropped(brief, tmp_path):
    c = _controller(brief, tmp_path); c.acknowledgement(["add_item"])
    assert c.after_acknowledgement("Okay.") == ""
    assert c.after_acknowledgement("Okay, and the delivery time?") == "And the delivery time?"
```

- [ ] **Step 2: Run; expect FAIL.**
- [ ] **Step 3: Implement:** `heard()` sets a `_noteworthy` flag when `worth_acknowledging`; `agent_spoke()` clears it with `_turn_open`; `acknowledgement()` also requires `_noteworthy`; `after()` returns `""` for a filler-only sentence (`okay|ok|alright|all right|sure`, optional `.`/`!`) and keeps stripping until a kept sentence. `CallController.add_line` calls `heard(text)` for restaurant lines.
- [ ] **Step 4: Run** `uv run pytest -q` → pass; README count.
- [ ] **Step 5: Replay** `uv run python replay_calls.py --base 4e23ff2` → differences only in confirm_order refusal messages on mismatch calls; read each one.
- [ ] **Step 6: Commit** `feat: say "Okay." only after something worth noting; drop a filler after it`

### Task 4: Live checks

- [ ] **Step 1:** Add `test_a_wrong_total_gets_the_codes_total` to `tests/live/test_turns.py` from report 20261206-165203 (restaurant: biryani 300 each, raita 50, delivery 100, no tax, no minimum; then "Sure, it'll be 900 rupees ... 30 minutes"): assert the bot's spoken reply contains "750". Run `RUN_LIVE=1 uv run pytest tests/live/test_turns.py -k wrong_total -q` → PASS.
- [ ] **Step 2:** Run the 14 live tests one at a time with 20 s gaps → all pass.
- [ ] **Step 3:** One voice-mode call: `ORDER_AGENT_ACK=on uv run python run_suite.py --audio --only happy_path --attempts 1` → pass; read it.
- [ ] **Step 4:** Scored run `uv run python run_suite.py --attempts 1 --sleep 20`; read every call by hand; scorecard row in NOTES.md.
