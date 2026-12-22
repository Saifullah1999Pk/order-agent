"""CallController stays as the restaurant call's façade: CallSession + RestaurantOrderJob (spec 011, T011)."""
import inspect
from datetime import datetime

from order_agent.controller.session import CallSession
from order_agent.jobs.restaurant_order.call import CallController
from order_agent.jobs.restaurant_order.job import RestaurantOrderJob
from order_agent.model.rules import OrderSession

NOW = datetime(2026, 11, 23, 19, 30)

# Today's CallController public API (before the split), as the heads and tests use it.
PUBLIC_API = (
    "session", "brief", "instructions", "perform", "restaurant_spoke", "over_budget_goodbye_said",
    "mismatch_goodbye_said", "no_prices_goodbye_said", "order_goodbye_said", "llm_turn_started",
    "function_calls_started", "llm_turn_ended", "channel_opened", "attach_hooks", "finish", "drop", "add_line",
    "agent_spoke", "acknowledgement", "after_acknowledgement", "tool_specs", "nudge_text", "opening_text", "finished",
    "transcript", "started_at", "report", "report_path", "reports_dir",
)


def test_call_controller_public_api_unchanged(brief, tmp_path):
    c = CallController(brief, reports_dir=tmp_path, now=NOW)
    assert [name for name in PUBLIC_API if not hasattr(c, name)] == []
    assert list(inspect.signature(CallController.__init__).parameters) == [
        "self", "brief", "reports_dir", "now", "hooks", "opening_wait_secs", "nudge_delay_secs", "sleep"]
    assert isinstance(c.session, OrderSession) and c.brief is brief
    assert c.order_goodbye_said() is False  # ignored: not confirmed, no hooks
    assert c.over_budget_goodbye_said() is None


def test_call_controller_is_session_plus_restaurant_job(brief, tmp_path):
    c = CallController(brief, reports_dir=tmp_path, now=NOW)
    assert isinstance(c, CallSession)
    assert isinstance(c.job, RestaurantOrderJob)
    assert c.session is c.job.session and c.brief is c.job.brief
    assert c.started_at == NOW
    assert c.instructions == c.job.instructions()
    assert c.tool_specs() == c.job.tool_specs()
    assert c.nudge_text == c.job.nudge_text()
    assert c.opening_text == c.job.opening.text
