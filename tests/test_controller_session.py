import asyncio
import inspect
import json
from datetime import datetime
from decimal import Decimal

import pytest

from order_agent.controller.nudge import MAX_NUDGES, NUDGE_DELAY_SECS, NUDGE_TEXT
from order_agent.jobs.restaurant_order.prompt import build_system_prompt
from order_agent.controller.session import NudgeDecision, ToolOutcome
from order_agent.jobs.restaurant_order.call import CallController
from order_agent.jobs.restaurant_order.toolspecs import TOOL_SPECS
from order_agent.controller.tools import ToolOutcome as ToolsToolOutcome
from order_agent.model.report import TranscriptLine
from order_agent.model.rules import OrderSession

NOW = datetime(2026, 11, 23, 19, 30)
OPENING = "Nobody has spoken yet. Open the call: greet, say you'd like to place a delivery order."


def _controller(brief, tmp_path, **kwargs) -> CallController:
    c = CallController(brief, reports_dir=tmp_path, now=NOW, **kwargs)
    c.session.hear("Biryani is Rs 900; delivery Rs 150; total Rs 1950. No tax, no minimum order. Delivery takes 45 minutes.")  # spec 004: the restaurant stated the amounts these tests record
    return c


def test_core_attributes(brief, tmp_path):
    c = _controller(brief, tmp_path)
    assert isinstance(c.session, OrderSession)
    assert c.transcript == []
    assert c.instructions == build_system_prompt(brief)
    assert c.opening_text == OPENING
    assert c.tool_specs() == TOOL_SPECS
    assert c.report is None and c.report_path is None


def test_no_settings_parameter():
    assert "settings" not in inspect.signature(CallController.__init__).parameters


def test_session_is_built_with_now(brief, tmp_path):
    c = _controller(brief, tmp_path)
    assert c.started_at == NOW
    assert c.session.state == OrderSession(brief, NOW).state


def test_add_line_appends_transcript_line(brief, tmp_path):
    c = _controller(brief, tmp_path)
    c.add_line("agent", "hi")
    assert len(c.transcript) == 1
    line = c.transcript[0]
    assert isinstance(line, TranscriptLine) and (line.role, line.text) == ("agent", "hi")


def test_nudge_decision_defaults():
    d = NudgeDecision(nudge=True)
    assert d.delay_secs == NUDGE_DELAY_SECS and d.text == NUDGE_TEXT


def test_tool_outcome_is_reexported():
    assert ToolOutcome is ToolsToolOutcome


class FakeHooks:
    def __init__(self, log=None):
        self.log = log if log is not None else []

    async def inject(self, text):
        self.log.append(("inject", text))

    async def hangup(self):
        self.log.append(("hangup",))


async def _no_sleep(_secs):
    return None


def _end_args(outcome="not_ordered", reason="done"):
    return {"outcome": outcome, "reason": reason}


async def test_attach_hooks_twice_raises(brief, tmp_path):
    c = _controller(brief, tmp_path)
    c.attach_hooks(FakeHooks())
    with pytest.raises(RuntimeError):
        c.attach_hooks(FakeHooks())


def test_attach_hooks_stores_hooks(brief, tmp_path):
    c = _controller(brief, tmp_path)
    fake = FakeHooks()
    c.attach_hooks(fake)
    assert c._hooks is fake


def test_attach_hooks_when_constructed_with_hooks_raises(brief, tmp_path):
    c = _controller(brief, tmp_path, hooks=FakeHooks())
    with pytest.raises(RuntimeError):
        c.attach_hooks(FakeHooks())


def _json_files(tmp_path):
    return list(tmp_path.glob("*.json"))


async def test_finish_writes_once(brief, tmp_path):
    c = _controller(brief, tmp_path)
    assert c.report is None and not c.finished
    first = await c.finish("not_ordered", "x")
    second = await c.finish("not_ordered", "y")
    assert first == second == c.report_path
    assert len(_json_files(tmp_path)) == 1
    assert c.report is not None and c.report.reason == "x" and c.finished


async def test_finish_is_safe_when_called_concurrently(brief, tmp_path):
    c = _controller(brief, tmp_path)
    paths = await asyncio.gather(c.finish("not_ordered", "a"), c.drop(), c.finish("not_ordered", "b"))
    assert len(set(paths)) == 1
    assert len(_json_files(tmp_path)) == 1


async def test_drop_writes_dropped_report(brief, tmp_path):
    c = _controller(brief, tmp_path)
    data = json.loads((await c.drop()).read_text(encoding="utf-8"))
    assert data["outcome"] == "call_dropped"
    assert data["reason"] == "call ended without end_call"


async def test_drop_after_finish_keeps_outcome(brief, tmp_path):
    c = _controller(brief, tmp_path)
    await c.finish("not_ordered", "x")
    data = json.loads((await c.drop()).read_text(encoding="utf-8"))
    assert data["outcome"] == "not_ordered"
    assert len(_json_files(tmp_path)) == 1


async def test_drop_after_confirm_mentions_confirmed_order_and_total(brief, tmp_path):
    c = _controller(brief, tmp_path)
    assert c.session.add_item("chicken biryani", 2, Decimal("900")).ok
    assert c.session.set_fees(Decimal("150"), Decimal("0")).ok
    assert c.session.set_minimum_order(Decimal("0")).ok  # spec 005: the restaurant said there is no minimum
    c.session.agent_said("Deliver to House 12, Street 4, F-7/2, Islamabad; my number is 0300-0000000.")  # spec 006: the agent gave its address and number
    assert c.session.confirm_order(Decimal("1950"), 45).ok
    data = json.loads((await c.drop()).read_text(encoding="utf-8"))
    assert data["reason"] == "call ended without end_call after the order was confirmed (total Rs 1950)"


async def test_add_line_lands_in_report(brief, tmp_path):
    c = _controller(brief, tmp_path)
    c.add_line("restaurant", "Hello")
    c.add_line("agent", "Hi, I'd like to order.")
    data = json.loads((await c.finish("not_ordered", "x")).read_text(encoding="utf-8"))
    assert [t["role"] for t in data["transcript"]] == ["restaurant", "agent"]


async def test_failed_write_leaves_no_report_so_a_later_call_retries(brief, tmp_path, monkeypatch):
    from order_agent.controller import session as session_module

    c = _controller(brief, tmp_path)
    real = session_module.write_report
    monkeypatch.setattr(session_module, "write_report", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
    with pytest.raises(OSError):
        await c.finish("not_ordered", "x")
    assert c.report is None and c.report_path is None and not c.finished
    monkeypatch.setattr(session_module, "write_report", real)
    assert (await c.drop()).exists()


def _spy(c, log):
    real = c.finish

    async def finish(outcome, reason):
        log.append("finish")
        return await real(outcome, reason)

    c.finish = finish


class OrderedHooks(FakeHooks):
    """Records hangup together with whether the report file existed at that moment."""

    def __init__(self, log, reports_dir):
        super().__init__(log)
        self._dir = reports_dir

    async def hangup(self):
        self.log.append("hangup")
        self.log.append(("report_exists_at_hangup", bool(list(self._dir.glob("*.json")))))


async def test_perform_dispatches_without_touching_hooks(brief, tmp_path):
    log = []
    c = _controller(brief, tmp_path, hooks=FakeHooks(log))
    out = await c.perform("add_item", {"name": "chicken biryani", "quantity": 2, "unit_price_pkr": 900})
    assert out.ok and out.run_llm and not out.ended
    assert log == []
    assert "Refused" in (await c.perform("nope", {})).message


async def test_successful_end_call_replies_then_finishes_then_hangs_up(brief, tmp_path):
    log = []
    c = _controller(brief, tmp_path, hooks=OrderedHooks(log, tmp_path))
    _spy(c, log)

    async def reply(outcome):
        log.append("reply")
        assert outcome.ok and not outcome.run_llm and outcome.ended

    out = await c.perform("end_call", _end_args(), reply=reply)
    assert out.ok and out.ended and not out.run_llm
    assert log == ["reply", "finish", "hangup", ("report_exists_at_hangup", True)]
    assert c.report is not None


async def test_reply_failure_does_not_skip_end_of_call_work(brief, tmp_path):
    log = []
    c = _controller(brief, tmp_path, hooks=OrderedHooks(log, tmp_path))
    _spy(c, log)

    async def reply(outcome):
        raise RuntimeError("socket closed")

    out = await c.perform("end_call", _end_args(), reply=reply)
    assert out.ok
    assert log[:2] == ["finish", "hangup"]


async def test_finish_failure_still_hangs_up_and_does_not_escape(brief, tmp_path):
    log = []
    blocked = tmp_path / "not_a_dir"
    blocked.write_text("x")
    c = CallController(brief, reports_dir=blocked, now=NOW, hooks=FakeHooks(log))
    out = await c.perform("end_call", _end_args())
    assert out.ok and out.ended
    assert log == [("hangup",)]
    assert c.report_path is None


async def test_end_call_write_failure_hangs_up_leaves_no_report_and_drop_retries(brief, tmp_path, monkeypatch):
    """Port of the legacy end-hook failure test: the hangup runs, nothing escapes, drop() retries the write."""
    from order_agent.controller import session as session_module

    log = []
    c = _controller(brief, tmp_path, hooks=FakeHooks(log))
    real = session_module.write_report
    monkeypatch.setattr(session_module, "write_report", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    out = await c.perform("end_call", _end_args())
    assert out.ok and out.ended
    assert log == [("hangup",)]
    assert c.report_path is None  # retried later by drop()
    monkeypatch.setattr(session_module, "write_report", real)
    assert (await c.drop()).exists() and c.finished


async def test_end_call_hangs_up_only_after_the_report_path_is_set(brief, tmp_path):
    """Port of the legacy end-hook success test: report written, then the pipeline ends."""
    seen = []

    class Hooks(FakeHooks):
        async def hangup(self):
            seen.append(c.report_path)

    c = _controller(brief, tmp_path, hooks=Hooks())
    await c.perform("end_call", _end_args())
    assert seen == [c.report_path] and c.report_path is not None


async def test_refused_end_call_does_not_finish_or_hang_up(brief, tmp_path):
    log = []
    c = _controller(brief, tmp_path, hooks=FakeHooks(log))
    # confirmed-order rule: ending as "ordered" before confirming is refused
    out = await c.perform("end_call", _end_args("ordered", "bought"))
    assert not out.ok and out.run_llm and not out.ended
    assert log == [] and not c.finished


async def test_end_call_with_hooks_none_writes_report(brief, tmp_path):
    c = _controller(brief, tmp_path)
    out = await c.perform("end_call", _end_args())
    assert out.ok and out.ended
    assert c.finished and len(_json_files(tmp_path)) == 1


async def test_end_call_after_late_attach_hangs_up_through_new_hooks(brief, tmp_path):
    c = _controller(brief, tmp_path)
    log = []
    c.attach_hooks(FakeHooks(log))
    await c.perform("end_call", _end_args())
    assert log == [("hangup",)]


async def _settle():
    for _ in range(10):
        await asyncio.sleep(0)


class Gate:
    """A fake sleep that records its delays and blocks until released."""

    def __init__(self):
        self.delays = []
        self.event = asyncio.Event()

    async def __call__(self, secs):
        self.delays.append(secs)
        await self.event.wait()


def _nudged(log):
    return [e for e in log if e == ("inject", NUDGE_TEXT)]


async def test_empty_turn_returns_decision_and_injects_nudge_once(brief, tmp_path):
    log = []
    c = _controller(brief, tmp_path, hooks=FakeHooks(log), sleep=_no_sleep)
    decision = c.llm_turn_ended("")
    assert decision == NudgeDecision(nudge=True)
    await _settle()
    assert log == [("inject", NUDGE_TEXT)]


async def test_nudge_delay_comes_from_constructor(brief, tmp_path):
    gate = Gate()
    c = _controller(brief, tmp_path, hooks=FakeHooks(), sleep=gate, nudge_delay_secs=7.5)
    decision = c.llm_turn_ended("")
    await _settle()
    assert decision.delay_secs == 7.5 and gate.delays == [7.5]


async def test_function_call_turn_is_not_nudged(brief, tmp_path):
    log = []
    c = _controller(brief, tmp_path, hooks=FakeHooks(log), sleep=_no_sleep)
    c.function_calls_started()
    assert c.llm_turn_ended("").nudge is False
    await _settle()
    assert log == []


async def test_non_blank_turn_is_not_nudged(brief, tmp_path):
    log = []
    c = _controller(brief, tmp_path, hooks=FakeHooks(log), sleep=_no_sleep)
    assert c.llm_turn_ended("Okay.").nudge is False
    await _settle()
    assert log == []


async def test_interrupted_turn_is_not_nudged(brief, tmp_path):
    log = []
    c = _controller(brief, tmp_path, hooks=FakeHooks(log), sleep=_no_sleep)
    assert c.llm_turn_ended("", interrupted=True).nudge is False
    await _settle()
    assert log == []


async def test_restaurant_turn_since_run_started_is_not_nudged(brief, tmp_path):
    log = []
    c = _controller(brief, tmp_path, hooks=FakeHooks(log), sleep=_no_sleep)
    c.llm_turn_started()
    c.restaurant_spoke()
    assert c.llm_turn_ended("").nudge is False
    await _settle()
    assert log == []


async def test_restaurant_spoke_cancels_pending_nudge_and_resets_counter(brief, tmp_path):
    gate = Gate()
    log = []
    c = _controller(brief, tmp_path, hooks=FakeHooks(log), sleep=gate)
    for _ in range(MAX_NUDGES):
        assert c.llm_turn_ended("").nudge
    assert c.llm_turn_ended("").nudge is False  # budget used up
    await _settle()
    c.restaurant_spoke()
    gate.event.set()
    await _settle()
    assert log == []  # the pending nudge was cancelled
    c.llm_turn_started()
    assert c.llm_turn_ended("").nudge is True  # counter reset by the restaurant speaking


async def test_llm_turn_started_cancels_pending_nudge(brief, tmp_path):
    gate = Gate()
    log = []
    c = _controller(brief, tmp_path, hooks=FakeHooks(log), sleep=gate)
    c.llm_turn_ended("")
    await _settle()
    c.llm_turn_started()
    gate.event.set()
    await _settle()
    assert log == []


async def test_at_most_max_nudges_in_a_row(brief, tmp_path):
    log = []
    c = _controller(brief, tmp_path, hooks=FakeHooks(log), sleep=_no_sleep)
    results = []
    for _ in range(3):
        c.llm_turn_started()
        results.append(c.llm_turn_ended("").nudge)
        await _settle()
    assert results == [True, True, False]
    assert len(_nudged(log)) == 2


async def test_agent_line_only_for_non_blank_content(brief, tmp_path):
    c = _controller(brief, tmp_path)
    c.llm_turn_ended("Hello there")
    c.llm_turn_ended("  \n")
    assert [(t.role, t.text) for t in c.transcript] == [("agent", "Hello there")]


async def test_restaurant_line_only_when_text_given(brief, tmp_path):
    c = _controller(brief, tmp_path)
    c.restaurant_spoke("hi")
    c.restaurant_spoke()
    assert [(t.role, t.text) for t in c.transcript] == [("restaurant", "hi")]


async def test_no_nudge_fires_after_finish(brief, tmp_path):
    gate = Gate()
    log = []
    c = _controller(brief, tmp_path, hooks=FakeHooks(log), sleep=gate)
    c.llm_turn_ended("")
    await _settle()
    await c.finish("not_ordered", "x")
    gate.event.set()
    await _settle()
    assert log == []
    c.llm_turn_ended("")  # and none is scheduled afterwards
    await _settle()
    assert log == []


async def test_end_call_cancels_pending_nudge_before_hangup(brief, tmp_path):
    gate = Gate()
    log = []
    c = _controller(brief, tmp_path, hooks=FakeHooks(log), sleep=gate)
    c.llm_turn_ended("")
    await _settle()
    await c.perform("end_call", _end_args())
    gate.event.set()
    await _settle()
    assert log == [("hangup",)]


async def test_hooks_none_never_schedules_anything(brief, tmp_path):
    gate = Gate()
    c = _controller(brief, tmp_path, sleep=gate)
    assert c.llm_turn_ended("").nudge is True
    await _settle()
    assert gate.delays == []


async def test_nudge_goes_through_hooks_attached_later(brief, tmp_path):
    log = []
    c = _controller(brief, tmp_path, sleep=_no_sleep)
    c.llm_turn_ended("")  # no hooks yet: nothing scheduled
    await _settle()
    c.attach_hooks(FakeHooks(log))
    c.llm_turn_started()
    c.llm_turn_ended("")
    await _settle()
    assert log == [("inject", NUDGE_TEXT)]


async def test_opening_injects_after_wait_once(brief, tmp_path):
    gate = Gate()
    log = []
    c = _controller(brief, tmp_path, hooks=FakeHooks(log), sleep=gate, opening_wait_secs=4.0)
    c.channel_opened()
    await _settle()
    assert log == [] and gate.delays == [4.0]
    gate.event.set()
    await _settle()
    assert log == [("inject", c.opening_text)]


async def test_opening_skipped_if_restaurant_spoke_first(brief, tmp_path):
    gate = Gate()
    log = []
    c = _controller(brief, tmp_path, hooks=FakeHooks(log), sleep=gate)
    c.channel_opened()
    await _settle()
    c.restaurant_spoke()
    gate.event.set()
    await _settle()
    assert log == []


async def test_opening_skipped_if_restaurant_spoke_before_channel_opened(brief, tmp_path):
    log = []
    c = _controller(brief, tmp_path, hooks=FakeHooks(log), sleep=_no_sleep)
    c.restaurant_spoke()
    c.channel_opened()
    await _settle()
    assert log == []


async def test_opening_skipped_if_call_finished_first(brief, tmp_path):
    gate = Gate()
    log = []
    c = _controller(brief, tmp_path, hooks=FakeHooks(log), sleep=gate)
    c.channel_opened()
    await _settle()
    await c.finish("not_ordered", "x")
    gate.event.set()
    await _settle()
    assert log == []


async def test_channel_opened_with_hooks_none_is_a_noop(brief, tmp_path):
    gate = Gate()
    c = _controller(brief, tmp_path, sleep=gate)
    c.channel_opened()
    await _settle()
    assert gate.delays == []


async def test_channel_opened_twice_injects_once(brief, tmp_path):
    log = []
    c = _controller(brief, tmp_path, hooks=FakeHooks(log), sleep=_no_sleep)
    c.channel_opened()
    c.channel_opened()
    await _settle()
    assert log == [("inject", c.opening_text)]


async def test_attach_hooks_after_finish_is_accepted_and_inert(brief, tmp_path):
    c = _controller(brief, tmp_path, sleep=_no_sleep)
    await c.finish("not_ordered", "x")
    fake = FakeHooks()
    c.attach_hooks(fake)  # accepted
    c.channel_opened()
    c.llm_turn_ended("")
    await _settle()
    assert fake.log == []


def test_package_exports_public_api():
    import order_agent.jobs.restaurant_order.call as pkg
    from order_agent.controller.session import CallHooks, NudgeDecision
    from order_agent.jobs.restaurant_order.call import CallController
    from order_agent.controller.tools import ToolOutcome

    assert pkg.CallController is CallController
    assert pkg.CallHooks is CallHooks
    assert pkg.NudgeDecision is NudgeDecision
    assert pkg.ToolOutcome is ToolOutcome


async def test_drop_cancels_pending_nudge_and_opening_even_if_the_report_write_fails(brief, tmp_path, monkeypatch):
    """Parity with bot.py's disconnect handler, which cancelled the timers before writing the report."""
    from order_agent.controller import session as session_module

    gate = Gate()
    log = []
    c = _controller(brief, tmp_path, hooks=FakeHooks(log), sleep=gate)
    c.channel_opened()
    c.llm_turn_ended("")
    await _settle()
    monkeypatch.setattr(session_module, "write_report", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
    with pytest.raises(OSError):
        await c.drop()
    gate.event.set()
    await _settle()
    assert log == []


async def test_controller_brief_follows_plan(make_brief, tmp_path):
    menu = make_brief(wanted=[], goal="BBQ dinner for two", restaurant="Bundu Khan", budget_pkr=Decimal("3000"))
    c = CallController(menu, reports_dir=tmp_path, now=NOW)
    prompt = c.instructions
    c.session.agent_said("What do you have in BBQ, and the prices?")
    c.session.hear("We have chicken tikka boti nine hundred and naan fifty")
    c.session.hear("No delivery fee, no tax and no minimum order.")
    assert (await c.perform("set_fees", {"delivery_fee_pkr": 0, "tax_pkr": 0})).ok
    assert (await c.perform("set_minimum_order", {"minimum_pkr": 0})).ok
    assert c.brief is menu
    outcome = await c.perform("plan_order", {"items": [{"name": "chicken tikka boti", "quantity": 2, "unit_price_pkr": 900},
                                                       {"name": "naan", "quantity": 4, "unit_price_pkr": 50}]})
    assert outcome.ok, outcome.message
    assert c.brief is c.session.brief and c.brief is not menu
    assert [(ln.item, ln.quantity) for ln in c.brief.wanted] == [("chicken tikka boti", 2), ("naan", 4)]
    assert c.brief.menu_mode and c.instructions == prompt  # still the menu prompt: the plan does not rewrite it
    added = await c.perform("add_item", {"name": "naan", "quantity": 4})
    assert added.ok, added.message
