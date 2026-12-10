"""Task 7: each call's brief comes from the page's /start body (or today's brief file when there is none)."""

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from order_agent.config import Settings
from order_agent.heads.voice.call_request import brief_for_call, karachi_now
from order_agent.model.brief import load_brief

ROOT = Path(__file__).resolve().parent.parent
RESTAURANTS = ROOT / "restaurants"
NOW = datetime(2026, 12, 9, 20, 0)


def _settings(**over) -> Settings:
    return Settings(brief_path=ROOT / "briefs" / "example.yaml", **over)


def _goal(**over) -> dict:
    goal = {"what": "Dinner for 2, something spicy", "budget_pkr": 3000, "avoid": ["beef"], "deliver_by": "22:00"}
    goal.update(over)
    return goal


@pytest.mark.parametrize("body", [None, {}])
def test_empty_body_uses_settings_brief(body):
    settings = _settings(call_time=datetime(2026, 12, 1, 12, 15))
    brief, names = brief_for_call(body, settings, NOW, restaurants_dir=RESTAURANTS)
    expected = load_brief(settings.brief_path).model_copy(update={"call_time": datetime(2026, 12, 1, 12, 15)})
    assert brief == expected
    assert not brief.menu_mode
    assert names is None


def test_empty_body_keeps_the_brief_call_time_without_override():
    brief, _ = brief_for_call({}, _settings(), NOW, restaurants_dir=RESTAURANTS)
    assert brief.call_time == load_brief(ROOT / "briefs" / "example.yaml").call_time


def test_body_builds_menu_brief():
    body = {"restaurant_id": "bundu_khan", "goal": _goal(budget_pkr=2000)}
    brief, names = brief_for_call(body, _settings(), NOW, restaurants_dir=RESTAURANTS)
    assert brief.menu_mode
    assert brief.restaurant == "Bundu Khan"
    assert brief.budget_pkr == Decimal("2000")
    assert brief.goal == "Dinner for 2, something spicy"
    assert "beef" in brief.never
    assert brief.call_time == NOW
    assert names is not None and "chicken tikka" in names and "naan" in names


def test_body_without_goal_uses_the_restaurant_goal():
    brief, names = brief_for_call({"restaurant_id": "crumble"}, _settings(), NOW, restaurants_dir=RESTAURANTS)
    assert brief.menu_mode and brief.restaurant == "Crumble"
    assert names


def test_unknown_restaurant_refused():
    with pytest.raises(ValueError, match="unknown restaurant"):
        brief_for_call({"restaurant_id": "kfc", "goal": _goal()}, _settings(), NOW, restaurants_dir=RESTAURANTS)


def test_bad_goal_refused():
    with pytest.raises(ValueError, match="budget_pkr"):
        brief_for_call(
            {"restaurant_id": "bundu_khan", "goal": _goal(budget_pkr=-5)}, _settings(), NOW, restaurants_dir=RESTAURANTS
        )


@pytest.mark.parametrize(
    "body",
    [
        {"goal": _goal()},  # no restaurant id
        {"restaurant_id": 7, "goal": _goal()},
        {"restaurant_id": "bundu_khan", "goal": "cheap dinner"},
        ["bundu_khan"],
    ],
)
def test_malformed_body_refused(body):
    with pytest.raises(ValueError):
        brief_for_call(body, _settings(), NOW, restaurants_dir=RESTAURANTS)


def test_karachi_now_is_utc_plus_5():
    now = karachi_now(datetime(2026, 12, 9, 3, 0, tzinfo=timezone.utc))
    assert now == datetime(2026, 12, 9, 8, 0)
    assert now.tzinfo is None


def test_karachi_now_reads_a_naive_time_as_utc():
    assert karachi_now(datetime(2026, 12, 9, 22, 30)) == datetime(2026, 12, 10, 3, 30)


def test_karachi_now_defaults_to_the_clock():
    before = datetime.now(timezone.utc)
    now = karachi_now()
    assert now.tzinfo is None
    assert abs((now - before.replace(tzinfo=None)).total_seconds() - 5 * 3600) < 60


# --- final review #3: deliver_by against the real clock

def test_menu_request_refuses_a_deliver_by_too_soon():
    from order_agent.heads.voice.call_request import menu_request

    body = {"restaurant_id": "bundu_khan", "goal": _goal(deliver_by="22:00")}
    with pytest.raises(ValueError) as refused:
        menu_request(body, RESTAURANTS, now=datetime(2026, 12, 9, 21, 30))
    assert str(refused.value) == "That delivery time is too soon: Bundu Khan needs about 45 minutes. Choose 22:15 or later."
    # the restaurant's own goal (no "goal" in the request) is checked too
    with pytest.raises(ValueError):
        menu_request({"restaurant_id": "bundu_khan"}, RESTAURANTS, now=datetime(2026, 12, 9, 21, 30))


def test_menu_request_accepts_a_deliver_by_after_midnight():
    from order_agent.heads.voice.call_request import menu_request

    body = {"restaurant_id": "bundu_khan", "goal": _goal(deliver_by="00:30")}
    restaurant, goal = menu_request(body, RESTAURANTS, now=datetime(2026, 12, 9, 23, 0))
    assert restaurant.id == "bundu_khan" and goal.deliver_by.hour == 0
