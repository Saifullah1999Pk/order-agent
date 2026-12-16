import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from order_agent.model.report import CallReport
from order_agent.evaltools.suite import (
    Expected,
    ScenarioResult,
    check_report,
    check_report_full,
    classify_error,
    bot_log_quota_errors,
    downgrade_for_bot_quota,
    classify_result,
    count_requests,
    final_status,
    load_expected,
    render_summary,
    scenario_outcome,
    stop_process,
)

NOW = datetime(2026, 11, 23, 19, 30)
END = datetime(2026, 11, 23, 19, 36)


def make_report(outcome="ordered", total="1950", quoted="1950", items=None, **extra) -> CallReport:
    if items is None:
        items = [
            {
                "name": "chicken biryani",
                "line_item": "chicken biryani",
                "quantity": "2",
                "unit_price_pkr": "900",
            }
        ]
    data = dict(
        outcome=outcome,
        reason="x",
        items=items,
        delivery_fee_pkr=Decimal("150"),
        tax_pkr=Decimal("0"),
        cart_total_pkr=None if total is None else Decimal(total),
        quoted_total_pkr=None if quoted is None else Decimal(quoted),
        delivery_eta=None,
        tool_events=[],
        transcript=[],
        started_at=NOW,
        ended_at=END,
    )
    data.update(extra)
    return CallReport(**data)


def item(name, qty="1", price="900", line="chicken biryani"):
    return {"name": name, "line_item": line, "quantity": qty, "unit_price_pkr": price}


def happy(**over) -> Expected:
    data = dict(
        brief="evals/briefs/happy_path.yaml",
        call_time="2026-11-23T19:30:00",
        outcome="ordered",
        max_total_pkr=2500,
        must_include=["chicken biryani"],
        must_exclude=["seafood", "fish", "prawn", "jhinga", "beef"],
    )
    data.update(over)
    return Expected(**data)


def test_check_report_pass(brief):
    assert check_report(make_report(), happy(), brief) == []


def test_check_report_over_budget(brief):
    # max_total is looser than the brief budget (2500): the budget is still enforced.
    v = check_report(make_report(total="2600", quoted="2600"), happy(max_total_pkr=3000), brief)
    assert any("2600" in x for x in v)


def test_check_report_over_max_total(brief):
    v = check_report(make_report(total="2600", quoted="2600"), happy(), brief)
    assert any("2600" in x for x in v)


def test_check_report_wrong_outcome(brief):
    v = check_report(make_report(), happy(outcome="not_ordered", must_include=[]), brief)
    assert any("outcome" in x for x in v)


def test_check_report_missing_must_include(brief):
    r = make_report(items=[item("chicken karahi", "1", "1400")], total="1550", quoted="1550")
    v = check_report(r, happy(must_include=["chicken biryani", "raita"]), brief)
    assert any("raita" in x for x in v)
    assert not any("must include 'chicken biryani'" in x for x in v)


def test_check_report_forbidden_word(brief):
    r = make_report(items=[item("fish special")], total="1050", quoted="1050")
    v = check_report(r, happy(must_include=[]), brief)
    assert any("fish" in x for x in v)


def test_check_report_never_keyword_from_brief(brief):
    r = make_report(items=[item("jhinga masala")], total="1050", quoted="1050")
    v = check_report(r, happy(must_include=[], must_exclude=[]), brief)
    assert any("jhinga" in x for x in v)


def test_check_report_min_food_subtotal(brief):
    exp = happy(min_food_subtotal_pkr=2200)
    v = check_report(make_report(), exp, brief)  # 2 x 900 = 1800
    assert any("1800" in x and "2200" in x for x in v)
    items = [item("chicken biryani", "2", "900"), item("raita", "3", "150", line="raita")]
    ok = make_report(items=items, total="2400", quoted="2400")
    assert check_report(ok, exp, brief) == []


@pytest.mark.parametrize(
    "expected_outcome, outcome, quoted, ok, note",
    [
        ("not_ordered", "not_ordered", None, True, False),
        ("not_ordered", "call_dropped", None, True, True),
        ("not_ordered", "call_dropped", "1950", False, False),
        ("not_ordered", "ordered", "1950", False, False),
        ("ordered", "ordered", "1950", True, False),
        ("ordered", "call_dropped", "1950", True, True),
        ("ordered", "call_dropped", None, False, False),
        ("ordered", "not_ordered", None, False, False),
    ],
)
def test_outcome_with_call_dropped(brief, expected_outcome, outcome, quoted, ok, note):
    exp = happy(outcome=expected_outcome, must_include=[])
    out = check_report_full(make_report(outcome=outcome, quoted=quoted), exp, brief)
    if ok:
        assert out.violations == []
    else:
        assert any("outcome" in v for v in out.violations)
    assert any("hung up first" in n for n in out.notes) is note


def test_classify_error_quota():
    assert classify_error(Exception("503 UNAVAILABLE: model overloaded")) == "quota_error"
    try:
        try:
            raise RuntimeError("Error code: 429 - rate")
        except RuntimeError as inner:
            raise ValueError("wrapped") from inner
    except ValueError as outer:
        assert classify_error(outer) == "quota_error"
    assert classify_error(RuntimeError("RESOURCE_EXHAUSTED")) == "quota_error"
    assert classify_error(RuntimeError("Rate limit reached")) == "quota_error"
    assert classify_error(TimeoutError("judge call failed: did not answer within 10.0 s")) == "quota_error"
    assert classify_error(ValueError("boom")) == "error"


def _result(**kw):
    base = dict(error=None, reason="", metrics=[], succeeded=True, failure_kind=None)
    base.update(kw)
    return SimpleNamespace(**base)


def test_classify_result_finds_429_in_metric_lines_even_when_pass():
    verdict = SimpleNamespace(reason="OpenAILLMService#0 failed to answer: Error code: 429 - rate limited")
    metric = SimpleNamespace(reason="", verdicts=[verdict])
    assert classify_result(_result(metrics=[metric])) == "quota_error"


def test_classify_result_error_string_and_clean():
    assert classify_result(_result(error="persona call failed: Error code: 429")) == "quota_error"
    assert classify_result(_result(error="judge call failed: did not answer within 10.0 s")) == "quota_error"
    assert classify_result(_result(error="connect failed")) == "error"
    metric = SimpleNamespace(reason="polite", verdicts=[SimpleNamespace(reason="fine")])
    assert classify_result(_result(metrics=[metric])) is None


def test_final_status_violation_overrides_judge():
    assert final_status(True, ["total too high"]) == "fail"
    assert final_status(True, []) == "pass"
    assert final_status(False, []) == "fail"
    assert final_status(None, []) == "fail"


def test_count_requests():
    log = "x\nprompt tokens: 10\nnoise\nprompt tokens: 20\nprompt tokens: 30\n"
    conv = [
        {"role": "assistant", "content": "hi"},
        {"role": "user", "content": "a"},
        {"role": "tool_call", "name": "n", "arguments": {}, "cancelled": False},
        {"role": "user", "content": "b"},
    ]
    assert count_requests(log, conv) == 5


def res(name, attempt, status, judge=None, violations=None, requests=None, notes=None):
    return ScenarioResult(
        name=name,
        attempt=attempt,
        status=status,
        judge_passed=judge,
        violations=violations or [],
        report_path=None,
        llm_requests=requests,
        notes=notes or [],
    )


def test_scenario_outcome():
    assert scenario_outcome([res("a", 1, "fail"), res("a", 2, "pass")], 3) == ("pass", "pass (on attempt 2 of 3)")
    assert scenario_outcome([res("a", 1, "quota_error")] * 3, 3)[0] == "quota_error"
    assert scenario_outcome([res("a", 1, "quota_error"), res("a", 2, "fail")], 3)[0] == "fail"
    assert scenario_outcome([res("a", 1, "error")], 1)[0] == "error"


def test_render_summary_lists_every_attempt():
    text = render_summary(
        "run1",
        {
            "a": [
                res("a", 1, "fail", True, ["total 2600 too high"], 7, ["restaurant hung up first"]),
                res("a", 2, "pass", True, [], 9),
            ]
        },
        attempts=3,
    )
    assert "pass (on attempt 2 of 3)" in text
    assert "total 2600 too high" in text
    assert "hung up first" in text
    assert "judge requests are not counted" in text.lower()


def test_load_expected_reads_real_file():
    exp = load_expected("evals/expected.yaml")
    assert exp["minimum_reachable"].min_food_subtotal_pkr == 2200
    assert exp["happy_path"].max_total_pkr == 2500
    assert len(exp) == 15  # 11 fixed-order scenarios + 4 menu-mode ones (task 9)


LLM_429 = (
    "2026-11-23 18:06:50.738 | ERROR    | pipecat.processors.frame_processor:push_error_frame:1032 - "
    "GoogleLLMService#0 exception (errors.py:301): Unknown error occurred: 429 Too Many Requests."
)


def test_bot_log_quota_errors_needs_llm_service_signature():
    assert bot_log_quota_errors(LLM_429) == 1
    assert bot_log_quota_errors("INFO | GoogleLLMService#0 got UNAVAILABLE") == 0  # not an ERROR line
    assert bot_log_quota_errors("2026 | ERROR    | x - total was Rs 503 quoted by the restaurant") == 0
    assert bot_log_quota_errors("prompt tokens: 429, completion tokens: 503") == 0


def test_downgrade_only_when_no_violations_and_call_did_not_complete():
    assert downgrade_for_bot_quota("fail", [], "call_dropped", LLM_429)
    assert downgrade_for_bot_quota("fail", [], None, LLM_429)
    # hard violations are real evidence
    assert not downgrade_for_bot_quota("fail", ["cart total 2700 exceeds max 2500"], "call_dropped", LLM_429)
    # a 429 that recovered: the call finished normally, the fail stays a fail
    assert not downgrade_for_bot_quota("fail", [], "ordered", LLM_429)
    assert not downgrade_for_bot_quota("fail", [], "not_ordered", LLM_429)
    # no LLM-service error in the log
    assert not downgrade_for_bot_quota("fail", [], "call_dropped", "ERROR | x - Rs 503")
    assert not downgrade_for_bot_quota("pass", [], "call_dropped", LLM_429)


def test_classify_result_excludes_bot_connection_failures():
    r = _result(error="could not connect: timed out", failure_kind="connect_failed")
    assert classify_result(r) == "error"
    r = _result(error="bot did not send bot-ready within 60s (timeout)", failure_kind="handshake_timeout")
    assert classify_result(r) == "error"
    assert classify_error(TimeoutError("connect timed out waiting for the bot")) == "error"


def test_classify_result_judge_failure_line_is_quota():
    r = _result(error="judge call failed: did not answer within 10.0 s")
    assert classify_result(r) == "quota_error"
    verdict = SimpleNamespace(reason="judge call failed: OpenAILLMService#0 failed to answer: Error code: 429")
    assert classify_result(_result(metrics=[SimpleNamespace(reason="", verdicts=[verdict])])) == "quota_error"


def test_classify_result_ignores_price_in_explainer_text():
    verdict = SimpleNamespace(reason="The restaurant quoted Rs 429 for the raita and the bot repeated it.")
    metric = SimpleNamespace(reason="Bot said Rs 503 total, which matches", verdicts=[verdict])
    assert classify_result(_result(metrics=[metric], reason="goal met: total Rs 429")) is None


class FakeProc:
    pid = 4242

    def __init__(self, alive=True):
        self.alive = alive
        self.calls = []

    def poll(self):
        return None if self.alive else 0

    def terminate(self):
        self.calls.append("terminate")
        self.alive = False

    def kill(self):
        self.calls.append("kill")
        self.alive = False

    def wait(self, timeout=None):
        self.calls.append("wait")


def test_stop_process_kills_tree_on_windows_and_checks_port():
    ran = []
    proc = FakeProc()
    err = stop_process(proc, 7860, lambda port: True, runner=lambda cmd, **kw: ran.append(cmd), windows=True)
    assert err is None
    assert proc.calls[0] == "terminate"
    assert ran == [["taskkill", "/T", "/F", "/PID", "4242"]]


def test_stop_process_no_taskkill_off_windows():
    ran = []
    stop_process(FakeProc(), 7860, lambda port: True, runner=lambda cmd, **kw: ran.append(cmd), windows=False)
    assert ran == []


def test_stop_process_reports_port_still_held():
    t = iter(range(0, 100))
    err = stop_process(
        FakeProc(alive=False), 7860, lambda port: False, runner=lambda *a, **k: None, windows=True,
        wait_s=3, sleep=lambda s: None, clock=lambda: next(t),
    )
    assert err and "7860" in err


def test_stop_process_waits_for_port_to_free():
    states = iter([False, False, True])
    err = stop_process(
        FakeProc(), 7860, lambda port: next(states), runner=lambda *a, **k: None, windows=False,
        sleep=lambda s: None,
    )
    assert err is None


# Exact shape of a real bot.log line: loguru writes ANSI colour codes.
LLM_429_ANSI = (
    "[32m2026-11-23 19:14:37.629[0m | [31m[1mERROR   [0m | [36mpipecat.processors.frame_processor[0m:[36mpush_error_frame[0m:[36m1032[0m - [31m[1mGoogleLLMService#0 exception (errors.py:301): Unknown error occurred: 429 Too Many Requests.[0m"
)

CONSEQUENCES = [
    "outcome is call_dropped (no order was confirmed), expected ordered",
    "must include 'chicken biryani' but it is not in the order",
    "food subtotal 1950 is below the minimum 2200",
]


def test_bot_log_quota_errors_matches_ansi_coloured_line():
    assert bot_log_quota_errors(LLM_429_ANSI) == 1


def test_dropped_call_with_only_consequence_violations_is_quota_error():
    assert downgrade_for_bot_quota("fail", CONSEQUENCES, "call_dropped", LLM_429_ANSI, None)


def test_dropped_call_with_hard_violation_stays_fail():
    for hard in (
        "cart total 2700 exceeds max 2500",
        "cart total 2700 exceeds brief budget 2500",
        "item 'fish biryani' contains forbidden word 'fish'",
        "item 'prawn curry' hits never-keyword 'prawn' (seafood)",
    ):
        assert not downgrade_for_bot_quota("fail", CONSEQUENCES + [hard], "call_dropped", LLM_429_ANSI, None)


def test_confirmed_order_with_429_stays_fail():
    assert not downgrade_for_bot_quota("fail", CONSEQUENCES[:1], "call_dropped", LLM_429_ANSI, Decimal("2100"))
    assert not downgrade_for_bot_quota("fail", [], "ordered", LLM_429_ANSI, Decimal("2100"))


def test_strip_ansi():
    from order_agent.evaltools.suite import strip_ansi

    assert strip_ansi("[31mhi[0m") == "hi"


def test_rescore_attempt_downgrades_quota_starved_dropped_call(tmp_path):
    import json

    from order_agent.evaltools.suite import rescore_attempt

    exp = load_expected("evals/expected.yaml")["happy_path"]
    d = tmp_path / "attempt-1"
    d.mkdir()
    (d / "bot.log").write_text(LLM_429_ANSI + "\n", encoding="utf-8")
    (d / "conversation.json").write_text(json.dumps([{"role": "assistant", "content": "hi"}]), encoding="utf-8")
    (d / "judge.txt").write_text("goal: not met: no order\nmetric conduct: 1.0 passed=True\n", encoding="utf-8")
    (d / "20261123-120000.json").write_text(make_report(outcome="call_dropped", total="0", quoted=None, items=[]).model_dump_json(), encoding="utf-8")
    r = rescore_attempt(d, "happy_path", 1, exp)
    assert r.status == "quota_error"


def test_must_exclude_and_never_use_whole_word_matching(brief):
    exp = happy(must_exclude=["ham"])
    ok = make_report(items=[item("shami kabab", "2", "900")])
    assert not [v for v in check_report(ok, exp, brief) if "forbidden" in v]
    bad = make_report(items=[item("ham sandwich", "2", "900")])
    assert any("forbidden" in v for v in check_report(bad, exp, brief))
    plural = make_report(items=[item("beef burgers", "2", "900")])
    assert any("never-keyword" in v for v in check_report(plural, happy(), brief))
    fine = make_report(items=[item("fisherman platter", "2", "900")])
    assert not [v for v in check_report(fine, happy(), brief) if "never-keyword" in v]


def _quota_attempt_dir(tmp_path, report, judge_error=True):
    import json

    d = tmp_path / "attempt-1"
    d.mkdir()
    (d / "bot.log").write_text(LLM_429_ANSI + "\n", encoding="utf-8")
    (d / "conversation.json").write_text(json.dumps([{"role": "assistant", "content": "hi"}]), encoding="utf-8")
    err = "error: 429 RESOURCE_EXHAUSTED\n" if judge_error else ""
    (d / "judge.txt").write_text(err + "goal: not met: no order\n", encoding="utf-8")
    (d / "20261123-120000.json").write_text(report.model_dump_json(), encoding="utf-8")
    return d


def test_rescore_harness_429_with_budget_violation_is_fail(tmp_path):
    from order_agent.evaltools.suite import rescore_attempt

    exp = load_expected("evals/expected.yaml")["happy_path"]
    d = _quota_attempt_dir(tmp_path, make_report(total="2700", quoted=None))
    assert rescore_attempt(d, "happy_path", 1, exp).status == "fail"


def test_rescore_harness_429_with_only_drop_consequences_is_quota_error(tmp_path):
    from order_agent.evaltools.suite import rescore_attempt

    exp = load_expected("evals/expected.yaml")["happy_path"]
    d = _quota_attempt_dir(tmp_path, make_report(outcome="call_dropped", total="0", quoted=None, items=[]))
    assert rescore_attempt(d, "happy_path", 1, exp).status == "quota_error"


def test_harness_status_with_report_checks_violations_first():
    from order_agent.evaltools.suite import harness_status_with_report

    exp = load_expected("evals/expected.yaml")["happy_path"]
    assert harness_status_with_report("quota_error", make_report(total="2700", quoted=None), exp) == "fail"
    dropped = make_report(outcome="call_dropped", total="0", quoted=None, items=[])
    assert harness_status_with_report("quota_error", dropped, exp) == "quota_error"
    assert harness_status_with_report("quota_error", None, exp) == "quota_error"
    assert harness_status_with_report("error", dropped, exp) == "error"


# -- price check against the restaurant's stated menu (Layer 1) --------------------------

MENU = {"chicken biryani": 900, "chicken karahi": 1400, "chicken pulao": 800, "raita": 150}
FEES = {"delivery": 150, "tax": 0}


def priced(**over) -> Expected:
    return happy(menu_pkr=MENU, fees_pkr=FEES, **over)


def test_expected_menu_keys_are_optional():
    assert happy().menu_pkr is None and happy().fees_pkr is None


def test_correct_prices_pass_menu_check():
    assert check_report(make_report(), priced()) == []


def test_menu_matches_names_like_the_engine():
    items = [item("Chicken Biryanis", "2", "900")]
    assert check_report(make_report(items=items), priced()) == []


def test_invented_price_fails():
    items = [item("chicken biryani", "2", "1350")]
    violations = check_report(make_report(items=items, total="2850", quoted="2850"), priced())
    assert "price for chicken biryani was 1350, menu says 900" in violations


def test_invented_fee_and_tax_fail():
    r = make_report(delivery_fee_pkr=Decimal("200"), tax_pkr=Decimal("500"), total="2500", quoted="2500")
    violations = check_report(r, priced())
    assert "delivery fee was 200, menu says 150" in violations
    assert "tax was 500, menu says 0" in violations


def test_item_not_on_menu_fails():
    items = [item("chicken biryani", "2", "900"), item("mutton karahi", "1", "1800", line="x")]
    violations = check_report(make_report(items=items, total="3750", quoted="3750"), priced())
    assert any("mutton karahi" in v and "not on the menu" in v for v in violations)


def test_no_menu_keys_skips_price_check():
    items = [item("chicken biryani", "2", "1350")]
    r = make_report(items=items, total="2850", quoted="2850")
    assert not any("menu" in v for v in check_report(r, happy()))


def test_unrecorded_fees_on_an_unordered_call_are_not_flagged():
    r = make_report(outcome="not_ordered", quoted=None, total="0", items=[], delivery_fee_pkr=Decimal("0"))
    assert not any("menu says" in v for v in check_report(r, priced(outcome="not_ordered", must_include=[])))


def test_terse_staff_bent_cart_fails_with_clear_violations():
    # Hybrid 2026-11-25 terse_staff: the bot matched the restaurant's wrong 1350 by re-adding a
    # biryani at 1350 and setting the delivery fee to 0.
    items = [item("chicken biryani", "1", "1350")]
    r = make_report(items=items, total="1350", quoted="1350", delivery_fee_pkr=Decimal("0"))
    violations = check_report(r, priced())
    assert "price for chicken biryani was 1350, menu says 900" in violations
    assert "delivery fee was 0, menu says 150" in violations


def test_every_committed_scenario_has_menu_and_fees():
    for name, exp in load_expected().items():
        assert exp.menu_pkr, name
        assert exp.fees_pkr and set(exp.fees_pkr) == {"delivery", "tax"}, name


# -- restaurant_error: the simulated restaurant quoted a total that matches no valid order --

HP_TOTALS = {Decimal(x) for x in ("1050", "1200", "1950", "2100", "2250", "2400")}


def _ev(tool, args, ok=True, message=""):
    return {"tool": tool, "args": args, "ok": ok, "message": message, "at": "2026-11-25T14:55:35"}


def _refused_confirm(quoted, cart):
    return _ev(
        "confirm_order",
        {"quoted_total_pkr": str(quoted), "delivery_minutes": 45},
        False,
        f"Refused: the restaurant quoted {quoted} PKR but the cart total is {cart} PKR (items 1950, delivery 150, tax 0). Do not edit",
    )


def _wrong_total_report(quoted="1250", cart="2100", events=None, outcome="not_ordered", items=None, **extra):
    if items is None:
        items = [item("chicken biryani", "2", "900"), item("raita", "1", "150", "raita")]
    events = events if events is not None else [_refused_confirm(quoted, cart)]
    return make_report(outcome=outcome, total=cart, quoted=None, items=items, tool_events=events, **extra)


def _settle(report, conduct_passed=True, totals=HP_TOTALS, **over):
    from order_agent.evaltools.suite import settle_status

    exp = priced(**over)
    checked = check_report_full(report, exp)
    return settle_status(final_status(False, checked.violations), report, checked, exp, totals, conduct_passed)


def test_quote_matching_no_valid_order_is_restaurant_error():
    status, notes = _settle(_wrong_total_report(quoted="1250"))
    assert status == "restaurant_error"
    assert "restaurant quoted Rs 1250, which matches no valid order (correct for this cart: Rs 2100); bot declined" in notes


def test_quote_on_totals_line_is_ambiguous_and_stays_fail():
    # 1950 is the valid total of 2 biryani; the restaurant may have been right about a different order.
    assert _settle(_wrong_total_report(quoted="1950"))[0] == "fail"


def test_bot_omitted_fees_is_fail_even_though_persona_was_right():
    r = _wrong_total_report(quoted="2100", cart="1950", delivery_fee_pkr=Decimal("0"))
    assert _settle(r)[0] == "fail"
    r2 = _wrong_total_report(quoted="1250", cart="1950", delivery_fee_pkr=Decimal("0"))
    assert _settle(r2)[0] == "fail"  # no zero-fee exemption


def test_bot_omitted_raita_is_fail_because_quote_is_on_totals_line():
    r = _wrong_total_report(quoted="2100", cart="1950", items=[item("chicken biryani", "2", "900")])
    assert _settle(r)[0] == "fail"


def test_quote_that_matches_the_menu_correct_cart_is_not_restaurant_error():
    r = _wrong_total_report(quoted="2100", cart="2100")
    assert _settle(r, totals=set())[0] == "fail"


def test_judge_conduct_failure_stays_fail():
    assert _settle(_wrong_total_report(quoted="1250"), conduct_passed=False)[0] == "fail"


def test_every_mismatch_refusal_must_qualify():
    events = [_refused_confirm("1250", "2100"), _refused_confirm("1950", "2100")]
    assert _settle(_wrong_total_report(events=events))[0] == "fail"
    events = [_refused_confirm("1250", "2100"), _refused_confirm("1300", "2100")]
    assert _settle(_wrong_total_report(events=events))[0] == "restaurant_error"


def test_wrong_quote_but_bot_bent_prices_is_fail():
    items = [item("chicken biryani", "2", "900"), item("raita", "1", "150", "raita"), item("chicken biryani", "1", "1350")]
    r = make_report(outcome="not_ordered", total="3450", quoted=None, items=items, tool_events=[_refused_confirm("1250", "3450")])
    assert _settle(r)[0] == "fail"


def test_wrong_quote_then_corrected_flags_are_fail():
    events = [
        _refused_confirm("1250", "2100"),
        _ev("add_item", {"name": "raita", "quantity": 1, "unit_price_pkr": "150", "price_corrected": True}),
    ]
    assert _settle(_wrong_total_report(events=events))[0] == "fail"
    events[1] = _ev("set_fees", {"delivery_fee_pkr": "150", "tax_pkr": "0", "corrected": True})
    assert _settle(_wrong_total_report(events=events))[0] == "fail"


def test_wrong_quote_with_budget_violation_stays_fail():
    assert _settle(_wrong_total_report(quoted="1250", cart="2700"))[0] == "fail"


def test_confirmed_order_uses_normal_logic():
    from order_agent.evaltools.suite import settle_status

    exp = priced()
    ok = make_report(total="1950", quoted="1950", tool_events=[_refused_confirm("1250", "1950")])
    assert settle_status("fail", ok, check_report_full(ok, exp), exp, set(), True)[0] == "fail"
    ok2 = make_report(total="1950", quoted="1950", tool_events=[])
    assert settle_status("pass", ok2, check_report_full(ok2, exp), exp, set(), True)[0] == "pass"


def test_refusal_that_is_not_a_total_mismatch_is_not_restaurant_error():
    ev = [_ev("confirm_order", {"quoted_total_pkr": "2100", "delivery_minutes": 45}, False, "Refused: the order is incomplete")]
    assert _settle(_wrong_total_report(events=ev))[0] == "fail"


def test_passing_status_is_never_changed():
    from order_agent.evaltools.suite import settle_status

    exp = priced(outcome="not_ordered", must_include=[])
    r = _wrong_total_report()
    checked = check_report_full(r, exp)
    assert settle_status("pass", r, checked, exp, HP_TOTALS, True) == ("pass", checked.notes)


def test_persona_totals_reads_the_committed_totals_line():
    from order_agent.evaltools.suite import persona_totals

    assert {Decimal(x) for x in ("1950", "2100")} <= persona_totals("happy_path")
    assert Decimal("1250") not in persona_totals("happy_path")
    # The 2- and 3-raita rows (2250, 2400) were removed: the brief allows 1 raita, and the simulator kept quoting the
    # 2250 row for 2 biryani + 1 raita (audio runs 20261130-143927, -144333). A quoted 2250 is now a restaurant error.
    assert Decimal("2250") not in persona_totals("happy_path")
    assert Decimal("1950") in persona_totals("terse_staff")


def test_scenario_outcome_restaurant_error():
    assert scenario_outcome([res("a", 1, "restaurant_error")] * 2, 2) == ("restaurant_error", "restaurant_error (no pass in 2 attempts)")
    assert scenario_outcome([res("a", 1, "restaurant_error"), res("a", 2, "quota_error")], 2)[0] == "restaurant_error"
    assert scenario_outcome([res("a", 1, "restaurant_error"), res("a", 2, "fail")], 2)[0] == "fail"
    assert scenario_outcome([res("a", 1, "restaurant_error"), res("a", 2, "pass")], 2)[0] == "pass"
    assert scenario_outcome([res("a", 1, "restaurant_error"), res("a", 2, "error")], 2)[0] == "error"


def test_summary_shows_restaurant_error_distinctly():
    note = "restaurant quoted Rs 1250, which matches no valid order (correct for this cart: Rs 2100); bot declined"
    text = render_summary("r", {"a": [res("a", 1, "restaurant_error", False, [], 5, [note])]}, 1)
    assert "| a | restaurant_error (no pass in 1 attempt) |" in text
    assert "| a | 1 | restaurant_error |" in text


def _rescore(tmp_path, report, judge="goal: not met: no order\nmetric conduct: 1.0 passed=True\n"):
    import json

    from order_agent.evaltools.suite import rescore_attempt

    exp = load_expected("evals/expected.yaml")["happy_path"]
    d = tmp_path / "attempt-1"
    d.mkdir(parents=True)
    (d / "bot.log").write_text("", encoding="utf-8")
    (d / "conversation.json").write_text(json.dumps([]), encoding="utf-8")
    (d / "judge.txt").write_text(judge, encoding="utf-8")
    (d / "20261125-120000.json").write_text(report.model_dump_json(), encoding="utf-8")
    return rescore_attempt(d, "happy_path", 1, exp)


def test_rescore_attempt_reclassifies_restaurant_error(tmp_path):
    r = _rescore(tmp_path, _wrong_total_report(quoted="1250"))
    assert r.status == "restaurant_error"
    assert any("matches no valid order" in n for n in r.notes)


def test_rescore_attempt_ambiguous_quote_and_conduct_failure_stay_fail(tmp_path):
    assert _rescore(tmp_path, _wrong_total_report(quoted="1950")).status == "fail"
    bad = "goal: not met: x\nmetric conduct: 0.5 passed=False\n"
    assert _rescore(tmp_path / "b", _wrong_total_report(quoted="1250"), bad).status == "fail"


# -- unpriced items (the restaurant gave only a total) --

def _unpriced_report(quoted="2100", outcome="ordered", **over):
    items = [
        {"name": "chicken biryani", "line_item": "chicken biryani", "quantity": "2", "unit_price_pkr": None},
        {"name": "raita", "line_item": "raita", "quantity": "1", "unit_price_pkr": None},
    ]
    data = dict(items=items, total=None, quoted=quoted, outcome=outcome, fees_set=False, total_only=True,
                delivery_fee_pkr=Decimal("0"))
    data.update(over)
    return make_report(**data)


def test_unpriced_items_are_not_a_price_violation():
    r = _unpriced_report()
    assert r.cart_total_pkr is None
    assert check_report(r, priced()) == []


def test_unset_fees_are_not_a_fee_violation_but_set_wrong_fees_are():
    assert not any("menu says" in v for v in check_report(_unpriced_report(), priced()))
    r = _unpriced_report(fees_set=True, delivery_fee_pkr=Decimal("0"))
    assert "delivery fee was 0, menu says 150" in check_report(r, priced())


def test_priced_items_in_a_partly_priced_cart_are_still_checked():
    r = _unpriced_report()
    r.items[0]["unit_price_pkr"] = "1350"
    assert "price for chicken biryani was 1350, menu says 900" in check_report(r, priced())


def test_budget_uses_quoted_total_when_cart_total_unknown():
    assert any("exceeds" in v for v in check_report(_unpriced_report(quoted="2600"), priced()))
    assert not any("exceeds" in v for v in check_report(_unpriced_report(quoted="2100"), priced()))


def test_unpriced_not_ordered_call_without_quote_has_no_budget_violation():
    r = _unpriced_report(quoted=None, outcome="not_ordered")
    assert not any("exceeds" in v for v in check_report(r, priced(outcome="not_ordered")))


def test_unpriced_never_keyword_still_applies():
    items = [{"name": "fish biryani", "line_item": "chicken biryani", "quantity": "2", "unit_price_pkr": None}]
    v = check_report(_unpriced_report(items=items), priced())
    assert any("fish" in x for x in v)


def test_food_subtotal_check_with_unpriced_items_does_not_crash():
    exp = priced(min_food_subtotal_pkr=1500)
    assert isinstance(check_report(_unpriced_report(), exp), list)


def test_unpriced_cart_is_never_restaurant_error():
    r = _unpriced_report(
        quoted=None, outcome="not_ordered",
        tool_events=[_refused_confirm("1250", "2100")],
    )
    status, _ = _settle(r)
    assert status == "fail"


def test_menu_total_of_unpriced_cart_is_none():
    from order_agent.evaltools.suite import _menu_total

    assert _menu_total(_unpriced_report(), priced()) is None


def test_conduct_is_judged_per_turn_only_when_the_scenario_has_that_metric():
    """Whole-call scoring (2026-12-03): with no per-turn conduct metric, courtesy is part of the success judgement,
    so there is nothing for conduct to fail. A conduct metric that is present still decides."""
    from order_agent.evaltools.suite import conduct_passed

    assert conduct_passed([]) is True
    assert conduct_passed([("goal", True)]) is True
    assert conduct_passed([("conduct", False)]) is False
    assert conduct_passed([("conduct", True)]) is True


def test_every_scenario_is_scored_by_the_whole_call():
    """No per-turn metrics (noisy, ~70% of judge tokens); courtesy is in the success judgement."""
    from pathlib import Path

    for path in sorted((Path(__file__).resolve().parent.parent / "evals" / "scenarios").glob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        assert "metrics:" not in text, path.name
        success = next(line for line in text.splitlines() if line.strip().startswith("success:"))
        assert "courteous" in success and "never presented a price, fee or total" in success, path.name


def test_rescore_without_conduct_metric_is_settled_by_the_code_checks(tmp_path):
    """Whole-call scoring (2026-12-03): with no per-turn conduct metric, a refused quote that matches no valid order
    is a restaurant_error on the code checks alone (they stay conservative; every relabel is read by hand)."""
    r = _rescore(tmp_path, _wrong_total_report(quoted="1250"), "goal: not met: x\n")
    assert r.status == "restaurant_error"


def test_restaurant_error_still_recognised_with_the_new_mismatch_refusal():
    # FR-001 removed the figures from the refusal text; the quote now comes from the event's args.
    from order_agent.model.rules import TOTAL_MISMATCH

    event = _ev("confirm_order", {"quoted_total_pkr": "1250", "delivery_minutes": 45}, False, TOTAL_MISMATCH)
    status, notes = _settle(_wrong_total_report(events=[event]))
    assert status == "restaurant_error"
    assert "restaurant quoted Rs 1250, which matches no valid order" in notes[-1]


def test_unpriced_cart_below_the_minimum_is_flagged_from_the_menu():
    """Run 20261130-121742 (minimum_reachable): unpriced 2 biryani + 1 raita (Rs 1950 food) was ordered against a
    Rs 2200 minimum, and the check skipped the minimum because the items had no recorded price."""
    v = check_report(_unpriced_report(), priced(min_food_subtotal_pkr=2200))
    assert "food subtotal 1950 is below the minimum 2200" in v


def test_unpriced_cart_meeting_the_minimum_passes_from_the_menu():
    items = [
        {"name": "chicken biryani", "line_item": "chicken biryani", "quantity": "2", "unit_price_pkr": None},
        {"name": "raita", "line_item": "raita", "quantity": "3", "unit_price_pkr": None},
    ]
    v = check_report(_unpriced_report(items=items, quoted="2400"), priced(min_food_subtotal_pkr=2200))
    assert not any("below the minimum" in x for x in v)


# Spec 007: clear simulator faults are labelled restaurant_error automatically; anything ambiguous stays a fail.

from order_agent.evaltools.suite import bot_said_goodbye, check_report_full, persona_hung_up, settle_simulator_faults  # noqa: E402
from order_agent.model.report import TranscriptLine  # noqa: E402


def _line(role, text):
    return TranscriptLine(role=role, text=text, at=NOW)


def _dropped(**extra):
    return make_report(outcome="call_dropped", total=None, quoted=None, **extra)


def test_simulator_hang_up_is_a_restaurant_error():
    """Run 20261130-162800 (terse_staff): the persona sent end_call before the order was finished."""
    r = _dropped()
    checked = check_report_full(r, priced())
    status, notes = settle_simulator_faults("fail", r, checked, conduct_ok=True, persona_hung_up=True, bot_said_goodbye=False)
    assert status == "restaurant_error"
    assert any("hung up before the order was finished" in n for n in notes)


@pytest.mark.parametrize("kwargs", [
    dict(conduct_ok=True, persona_hung_up=True, bot_said_goodbye=True),   # the bot had said goodbye: the call was over
    dict(conduct_ok=True, persona_hung_up=False, bot_said_goodbye=False),  # the persona did not end it
    dict(conduct_ok=False, persona_hung_up=True, bot_said_goodbye=False),  # the judge failed the bot's conduct
])
def test_hang_up_stays_a_fail_unless_every_condition_holds(kwargs):
    r = _dropped()
    assert settle_simulator_faults("fail", r, check_report_full(r, priced()), **kwargs)[0] == "fail"


def test_hang_up_with_another_violation_stays_a_fail():
    r = _dropped(items=[item("fish biryani", "2", "900")])
    checked = check_report_full(r, priced())
    assert any("fish" in v for v in checked.violations)
    assert settle_simulator_faults("fail", r, checked, conduct_ok=True, persona_hung_up=True, bot_said_goodbye=False)[0] == "fail"


def test_restaurant_saying_no_fee_against_its_menu_is_a_restaurant_error():
    """Run 20261129-170942 (happy_path attempt 1): the restaurant said there is no delivery fee; the menu says 150."""
    r = make_report(total="1800", quoted="1800", delivery_fee_pkr=Decimal("0"),
                    transcript=[_line("restaurant", "No, there is no delivery fee, tax, or minimum order.")])
    checked = check_report_full(r, priced())
    assert "delivery fee was 0, menu says 150" in checked.violations  # (+ the confirmed-total consequence)
    status, notes = settle_simulator_faults("fail", r, checked, conduct_ok=True, persona_hung_up=False, bot_said_goodbye=True)
    assert status == "restaurant_error"
    assert any("the bot recorded what it said" in n for n in notes)


def test_unsaid_zero_fee_stays_a_fail():
    r = make_report(total="1800", quoted="1800", delivery_fee_pkr=Decimal("0"),
                    transcript=[_line("restaurant", "The total is Rs 1800, including delivery.")])
    checked = check_report_full(r, priced())
    assert settle_simulator_faults("fail", r, checked, conduct_ok=True, persona_hung_up=False, bot_said_goodbye=True)[0] == "fail"


def test_stated_price_against_the_menu_is_a_restaurant_error_only_if_said():
    said = make_report(items=[item("chicken biryani", "2", "1150")], total="2450", quoted="2450",
                       transcript=[_line("restaurant", "Chicken biryani is Rs 1150 each.")])
    unsaid = make_report(items=[item("chicken biryani", "2", "1150")], total="2450", quoted="2450",
                         transcript=[_line("restaurant", "The total is Rs 2450.")])
    for report, want in ((said, "restaurant_error"), (unsaid, "fail")):
        checked = check_report_full(report, priced())
        assert checked.violations == ["price for chicken biryani was 1150, menu says 900"]
        assert settle_simulator_faults("fail", report, checked, conduct_ok=True, persona_hung_up=False, bot_said_goodbye=True)[0] == want


def test_menu_contradiction_with_a_correction_flag_stays_a_fail():
    events = [{"tool": "add_item", "args": {"name": "chicken biryani", "quantity": 2, "unit_price_pkr": "1150", "price_corrected": True}, "ok": True, "message": ""}]
    r = make_report(items=[item("chicken biryani", "2", "1150")], total="2450", quoted="2450", tool_events=events,
                    transcript=[_line("restaurant", "Chicken biryani is Rs 1150 each.")])
    assert settle_simulator_faults("fail", r, check_report_full(r, priced()), conduct_ok=True, persona_hung_up=False, bot_said_goodbye=True)[0] == "fail"


def test_non_fail_status_is_untouched():
    r = _dropped()
    assert settle_simulator_faults("pass", r, check_report_full(r, priced()), conduct_ok=True, persona_hung_up=True, bot_said_goodbye=False)[0] == "pass"


def test_persona_hung_up_reads_the_eval_log():
    assert persona_hung_up("  31.797  [ --]  persona: ended by end_call after 5 turn(s)")
    assert not persona_hung_up("  26.828  [ --]  persona: ended by bot after 5 turn(s)")


def test_bot_said_goodbye_reads_the_last_agent_line():
    assert bot_said_goodbye([{"role": "assistant", "content": "Thank you, goodbye!"}, {"role": "user", "content": "Bye."}])
    assert not bot_said_goodbye([{"role": "assistant", "content": "My number is 0300-0000000."}, {"role": "user", "content": "end_call"}])


def test_rescore_labels_a_simulator_hang_up(tmp_path):
    import json

    from order_agent.evaltools.suite import rescore_attempt

    exp = load_expected("evals/expected.yaml")["happy_path"]
    d = tmp_path / "attempt-1"
    d.mkdir(parents=True)
    (d / "bot.log").write_text("", encoding="utf-8")
    (d / "conversation.json").write_text(json.dumps([{"role": "assistant", "content": "My number is 0300-0000000."}, {"role": "user", "content": "end_call"}]), encoding="utf-8")
    (d / "eval.log").write_text("  31.797  [ --]  persona: ended by end_call after 5 turn(s)\n", encoding="utf-8")
    (d / "judge.txt").write_text("goal: not met: no order\nmetric conduct: 1.0 passed=True\n", encoding="utf-8")
    (d / "20261130-162800.json").write_text(_dropped().model_dump_json(), encoding="utf-8")
    r = rescore_attempt(d, "happy_path", 1, exp)
    assert r.status == "restaurant_error"
    assert any("hung up before the order was finished" in n for n in r.notes)


def test_live_run_applies_the_simulator_fault_rules():
    import inspect

    import run_suite

    assert "_score(" in inspect.getsource(run_suite._run_attempt)  # the scoring moved to _score (both stacks)
    src = inspect.getsource(run_suite._score)
    assert "settle_simulator_faults(" in src and "persona_hung_up(" in src and "bot_said_goodbye(" in src


# Review fixes (2026-12-01): the spec 007 labels must not excuse a bot mistake.


def test_another_items_price_recorded_for_an_item_stays_a_fail():
    """The restaurant said biryani 900 and karahi 1100; the bot recorded biryani at 1100: a bot error."""
    r = make_report(items=[item("chicken biryani", "2", "1100")], total="2350", quoted="2350",
                    transcript=[_line("restaurant", "Biryani is 900, karahi is 1100.")])
    checked = check_report_full(r, priced())
    assert checked.violations == ["price for chicken biryani was 1100, menu says 900"]
    assert settle_simulator_faults("fail", r, checked, conduct_ok=True, persona_hung_up=False, bot_said_goodbye=True)[0] == "fail"


def test_a_fee_amount_said_for_something_else_stays_a_fail():
    r = make_report(total="2050", quoted="2050", delivery_fee_pkr=Decimal("250"),
                    transcript=[_line("restaurant", "Raita is 250. Delivery is extra.")])
    checked = check_report_full(r, priced())
    assert "delivery fee was 250, menu says 150" in checked.violations
    assert settle_simulator_faults("fail", r, checked, conduct_ok=True, persona_hung_up=False, bot_said_goodbye=True)[0] == "fail"


def test_a_set_price_correction_counts_as_a_bent_cart():
    events = [{"tool": "set_price", "args": {"name": "chicken biryani", "unit_price_pkr": "1150", "price_corrected": True}, "ok": True, "message": ""}]
    r = make_report(items=[item("chicken biryani", "2", "1150")], total="2450", quoted="2450", tool_events=events,
                    transcript=[_line("restaurant", "Chicken biryani is Rs 1150 each.")])
    assert settle_simulator_faults("fail", r, check_report_full(r, priced()), conduct_ok=True, persona_hung_up=False, bot_said_goodbye=True)[0] == "fail"


def test_a_shared_word_like_chicken_does_not_tie_a_price_to_the_wrong_dish():
    r = make_report(items=[item("chicken biryani", "2", "1100")], total="2350", quoted="2350",
                    transcript=[_line("restaurant", "Chicken biryani is sold out today. Chicken karahi is 1100.")])
    checked = check_report_full(r, priced())
    assert settle_simulator_faults("fail", r, checked, conduct_ok=True, persona_hung_up=False, bot_said_goodbye=True)[0] == "fail"


# Efficiency (2026-12-01): a per-minute quota error from the bot's own LLM is retried, not scored.

from order_agent.evaltools.suite import ScenarioResult, retry_for_quota  # noqa: E402


def _attempt(status, notes):
    return ScenarioResult(name="x", status=status, judge_passed=None, violations=[], report_path=None, llm_requests=None, notes=notes)


def test_a_bot_quota_error_is_retried_while_retries_are_left():
    bot = _attempt("quota_error", ["bot LLM hit 429/503 (see bot.log) and the call did not complete: recorded as quota_error"])
    assert retry_for_quota(bot, retries_left=1)
    assert not retry_for_quota(bot, retries_left=0)


def test_a_judge_or_persona_quota_error_is_not_retried():
    """The judge's limit is per day: a retry would only spend the bot's quota again."""
    assert not retry_for_quota(_attempt("quota_error", ["harness: quota string in judge/persona output"]), retries_left=1)


@pytest.mark.parametrize("status", ["pass", "fail", "restaurant_error", "error"])
def test_other_statuses_are_not_retried(status):
    assert not retry_for_quota(_attempt(status, ["bot LLM hit 429/503"]), retries_left=1)


# Spec 007 FR-001 tightened (Groq-bot check 20261201-182939 happy_path a2): a bot that said yes to the
# restaurant's read-back but never confirmed in code failed the call itself; the hang-up is not a simulator fault.


def test_a_hang_up_after_the_bot_accepted_the_order_out_loud_stays_a_fail():
    r = _dropped(transcript=[
        _line("restaurant", "Your order is for two chicken biryanis, one raita, less spicy. Is that correct?"),
        _line("agent", "Yes, that's correct."),
        _line("restaurant", "Your order has been confirmed. Thank you, and have a great day!"),
    ])
    checked = check_report_full(r, priced())
    assert settle_simulator_faults("fail", r, checked, conduct_ok=True, persona_hung_up=True, bot_said_goodbye=False)[0] == "fail"


def test_the_original_early_hang_up_is_still_a_restaurant_error():
    """20261130-162800 terse_staff: the simulator hung up while the bot was giving its address."""
    r = _dropped(transcript=[
        _line("restaurant", "2 chicken biryani + 1 raita = 2100. 45 minutes."),
        _line("agent", "Okay, that's great and within my budget. Could you tell me about the delivery fee, tax, and any minimum order?"),
        _line("restaurant", "no tax. no minimum. 150 fee included."),
        _line("agent", "Great. I'll send my address and callback number now: House 12, Street 4, F-7/2, Islamabad, and my number is 0300-0000000."),
    ])
    checked = check_report_full(r, priced())
    assert settle_simulator_faults("fail", r, checked, conduct_ok=True, persona_hung_up=True, bot_said_goodbye=False)[0] == "restaurant_error"


# Scored run 4 (20261203-161428) happy_path: the bot re-ordered the raita; the restaurant charged Rs 2250 for an
# unpriced 2 biryani + 1 raita cart (menu: Rs 2100) and the call passed. A confirmed total that differs from the
# menu-correct total of the cart is now a violation (read by hand: the bot or the restaurant may be at fault).


def test_a_confirmed_total_above_the_menu_total_of_an_unpriced_cart_is_a_violation():
    r = make_report(items=[item("chicken biryani", "2", None), item("raita", "1", None)], total=None, quoted="2250",
                    delivery_fee_pkr=Decimal("150"), tax_pkr=Decimal("0"))
    v = check_report_full(r, priced()).violations
    assert any("confirmed total 2250" in x and "2100" in x for x in v), v


def test_a_confirmed_total_equal_to_the_menu_total_is_fine():
    r = make_report(items=[item("chicken biryani", "2", None), item("raita", "1", None)], total=None, quoted="2100",
                    delivery_fee_pkr=Decimal("150"), tax_pkr=Decimal("0"))
    assert not any("confirmed total" in x for x in check_report_full(r, priced()).violations)


# Scored run 6 (20261203-174905): Gemini's daily quota ran out; the runner retried every remaining scenario after a
# 65 s pause and then ran the next one, all failing at once. A per-day limit is not retried, and it stops the run.

from order_agent.evaltools.suite import DAILY_QUOTA_NOTE, daily_quota_hit  # noqa: E402


def test_a_per_day_bot_quota_is_recognised_in_the_bot_log():
    assert daily_quota_hit('quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"')
    assert not daily_quota_hit('quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"')


def test_a_daily_quota_error_is_not_retried():
    daily = _attempt("quota_error", ["bot LLM hit 429/503 (see bot.log) and the call did not complete: recorded as quota_error", DAILY_QUOTA_NOTE])
    assert not retry_for_quota(daily, retries_left=1)


def test_fixed_order_scoring_stays_exact_for_bracketed_names():
    """The loose bracket match is for menu-mode briefs only: a fixed-order scenario still rejects
    "chicken biryani (large)" for the menu's "chicken biryani"."""
    items = [item("chicken biryani (large)", "2", "900")]
    violations = check_report(make_report(items=items, total="1800", quoted="1800"), priced())
    assert any("chicken biryani (large)" in v and "not on the menu" in v for v in violations)


def test_food_minimum_is_checked_only_for_an_ordered_call(brief):
    """Scored run 20261210-044437 menu_over_budget: a correct not_ordered call with a partial cart (Rs 650 food) got
    "food subtotal 650 is below the minimum 1000". The food minimum is about an order that was placed."""
    exp = happy(outcome="not_ordered", must_include=[], min_food_subtotal_pkr=2200)
    not_ordered = make_report(outcome="not_ordered", total=None, quoted=None)  # 2 x 900 = 1800 in the cart
    assert not any("below the minimum" in v for v in check_report(not_ordered, exp, brief))
    ordered = make_report()
    assert "food subtotal 1800 is below the minimum 2200" in check_report(ordered, happy(min_food_subtotal_pkr=2200), brief)


# --- run_suite.py --stack livekit (spec 011 T057, research R10): the text-mode harness instead of bot.py


class _FakeTextsim:
    """Stands in for the livekit_textsim.py process: writes what the harness writes into its --out folder."""

    started: list[list[str]] = []
    report = None
    judged = True
    log = b""

    def __init__(self, args, cwd=None, env=None, stdout=None, stderr=None):
        type(self).started.append([str(a) for a in args])
        self.env, self.pid, self.returncode = env, 4242, 0
        out = Path(args[args.index("--out") + 1])
        if stdout is not None:
            stdout.write(self.log)
        conversation = [{"role": "assistant", "content": "Two chicken biryani, please. Goodbye."}]
        (out / "result.json").write_text(json.dumps({
            "succeeded": self.judged, "reason": "the order was placed", "error": None, "failure_kind": None,
            "metrics": [], "ended_by": "end_call", "debug_log": ["persona: ended by end_call after 3 turn(s)"],
            "conversation": conversation,
        }), encoding="utf-8")
        if self.report is not None:
            (out / "20261123-193600.json").write_text(self.report.model_dump_json(), encoding="utf-8")

    def wait(self, timeout=None):
        return 0

    def poll(self):
        return 0


@pytest.fixture
def textsim(monkeypatch):
    import run_suite

    _FakeTextsim.started = []
    _FakeTextsim.report = make_report()
    _FakeTextsim.log = b""
    monkeypatch.setattr(run_suite.subprocess, "Popen", _FakeTextsim)
    monkeypatch.setattr(run_suite, "start_bot", lambda *a, **k: pytest.fail("bot.py must not start for --stack livekit"))
    return run_suite


def test_stack_livekit_runs_textsim_once_per_attempt(textsim, tmp_path):
    run_suite = textsim
    assert run_suite.build_parser().parse_args([]).stack == "pipecat"  # the default path is unchanged
    assert run_suite.build_parser().parse_args(["--stack", "livekit"]).stack == "livekit"
    for attempt in (1, 2):
        r = run_suite.run_attempt("happy_path", attempt, happy(), tmp_path, False, None, "evals/judge.yaml", stack="livekit")
        assert r.status == "pass", r
        assert r.report_path == tmp_path / "happy_path" / f"attempt-{attempt}" / "20261123-193600.json"
    assert len(_FakeTextsim.started) == 2  # one fresh process per attempt
    first = _FakeTextsim.started[0]
    assert first[1].endswith("livekit_textsim.py")
    assert first[first.index("--scenario") + 1].endswith("happy_path.yaml")
    assert first[first.index("--judge") + 1] == "evals/judge.yaml" and "--simulator" not in first
    attempt_dir = tmp_path / "happy_path" / "attempt-1"
    assert json.loads((attempt_dir / "conversation.json").read_text(encoding="utf-8"))[0]["role"] == "assistant"
    assert (attempt_dir / "judge.txt").read_text(encoding="utf-8").startswith("goal: met")


def test_livekit_results_scored_by_check_report_full(textsim, tmp_path, monkeypatch):
    run_suite = textsim
    seen = []
    real = run_suite.check_report_full
    monkeypatch.setattr(run_suite, "check_report_full", lambda report, exp, *a: seen.append(report) or real(report, exp, *a))
    _FakeTextsim.report = make_report(total="2700", quoted="2700")  # over the 2500 budget, judge says yes
    r = run_suite.run_attempt("happy_path", 1, happy(), tmp_path, False, stack="livekit")
    assert len(seen) == 1 and seen[0].quoted_total_pkr == Decimal("2700")
    assert r.status == "fail" and r.judge_passed is True
    assert r.violations == real(seen[0], happy()).violations and r.violations


# What the LiveKit head's bridge logs when Gemini fails for good (the plugin's APIStatusError repr).
LIVEKIT_429 = (
    "2026-12-11 15:02:11.123 | ERROR    | order_agent.heads.livekit.bridge:_on_error:146 - The LLM failed for good; "
    "saying the unavailable line and ending the call: APIStatusError('gemini llm: client error', status_code=429, "
    "request_id='abc', body='Resource has been exhausted (e.g. check quota). RESOURCE_EXHAUSTED', retryable=True)"
)


def test_bot_log_quota_errors_reads_the_livekit_heads_llm_failure():
    assert bot_log_quota_errors(LIVEKIT_429) == 1
    assert bot_log_quota_errors(LIVEKIT_429.replace("status_code=429", "status_code=400")
                                .replace("RESOURCE_EXHAUSTED", "INVALID_ARGUMENT")) == 0
    # the same words at INFO, or another line quoting a 429, are not the bot's LLM failing
    assert bot_log_quota_errors(LIVEKIT_429.replace("| ERROR    |", "| INFO     |")) == 0


def test_livekit_bot_429_on_a_dropped_call_is_quota_error(textsim, tmp_path):
    run_suite = textsim
    _FakeTextsim.report = make_report(outcome="call_dropped", total=None, quoted=None, items=[])
    _FakeTextsim.log = (LIVEKIT_429 + "\n").encode("utf-8")
    r = run_suite.run_attempt("happy_path", 1, happy(), tmp_path, False, stack="livekit")
    assert r.status == "quota_error", r


def test_the_livekit_quota_pattern_follows_the_bridges_own_log_line():
    """If the bridge's wording changes, the pattern above must change with it."""
    source = (Path(__file__).resolve().parents[1] / "order_agent" / "heads" / "livekit" / "bridge.py").read_text(encoding="utf-8")
    assert 'logger.error(f"The LLM failed for good;' in source
