"""Each call's brief: from the page's /start body (a restaurant and a goal), or today's brief file without one."""

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from order_agent.config import Settings
from order_agent.model.brief import OrderBrief, load_brief
from order_agent.model.restaurant import GoalInput, Restaurant, brief_from_restaurant, list_restaurants, too_soon

# The server runs on UTC; the restaurants and the deliver-by times are in Pakistan (UTC+5, no DST).
# zoneinfo needs tzdata on Windows; it is in this venv (a pipecat dependency).
KARACHI = ZoneInfo("Asia/Karachi")


def karachi_now(utc_now: datetime | None = None) -> datetime:
    """The time in Karachi, naive (the briefs' call_time and deliver_by are naive local times).

    A naive utc_now is read as UTC."""
    if utc_now is None:
        utc_now = datetime.now(timezone.utc)
    elif utc_now.tzinfo is None:
        utc_now = utc_now.replace(tzinfo=timezone.utc)
    return utc_now.astimezone(KARACHI).replace(tzinfo=None)


def settings_brief(settings: Settings) -> OrderBrief:
    """The brief file named in the settings, with the ORDER_CALL_TIME override applied."""
    brief = load_brief(settings.brief_path)
    if settings.call_time:
        brief = brief.model_copy(update={"call_time": settings.call_time})
    return brief


def _goal_problem(exc: ValueError) -> str:
    """One plain line from a goal validation error (pydantic's ValidationError is a ValueError with errors())."""
    errors = getattr(exc, "errors", None)
    if not callable(errors):
        return str(exc)
    return "; ".join(f"{'.'.join(str(p) for p in e['loc']) or 'goal'}: {e['msg']}" for e in errors())


def menu_request(
    body: dict | None, restaurants_dir: Path = Path("restaurants"), now: datetime | None = None
) -> tuple[Restaurant, GoalInput] | None:
    """The restaurant and goal a call request asks for; None when there is no request (the developer client).

    {"restaurant_id": ..., "goal": {GoalInput fields}}; without "goal", the restaurant's ready-made goal.
    A malformed request, an unknown restaurant or an invalid goal raises ValueError with a plain message.
    With `now` (Karachi time), a deliver_by the restaurant cannot meet is refused too (final review: the 22:00
    default could be minutes away). The one place these rules live: POST /start (call_slot.py) checks with the
    clock; brief_for_call re-checks without it, so a bot starting seconds later never refuses a call /start let in."""
    if not body:
        return None
    if not isinstance(body, dict):
        raise ValueError("the call request must be an object with restaurant_id and goal")
    restaurant_id = body.get("restaurant_id")
    if not isinstance(restaurant_id, str) or not restaurant_id:
        raise ValueError("the call request has no restaurant_id")
    restaurant = next((r for r in list_restaurants(restaurants_dir) if r.id == restaurant_id), None)
    if restaurant is None:
        raise ValueError(f"unknown restaurant: {restaurant_id!r}")
    goal = body.get("goal")
    if goal is None:
        checked = restaurant.goal
    elif not isinstance(goal, dict):
        raise ValueError("the goal must be an object with what, budget_pkr, avoid and deliver_by")
    else:
        try:
            checked = GoalInput.model_validate(goal)
        except ValueError as exc:  # pydantic's ValidationError (no pydantic import in the voice head)
            raise ValueError(f"invalid goal: {_goal_problem(exc)}") from None
    if now is not None and (problem := too_soon(restaurant, checked.deliver_by, now)):
        raise ValueError(problem)
    return restaurant, checked


def brief_for_call(
    body: dict | None,
    settings: Settings,
    now: datetime,
    restaurants_dir: Path = Path("restaurants"),
) -> tuple[OrderBrief, list[str] | None]:
    """The brief for one call, and the restaurant's menu names (Whisper hints) in menu mode.

    No body (the developer client at /client/): today's brief file, and no menu names. Otherwise a menu-mode
    brief from menu_request (ValueError when the request is not valid)."""
    request = menu_request(body, restaurants_dir)
    if request is None:
        return settings_brief(settings), None
    restaurant, goal = request
    return brief_from_restaurant(restaurant, goal, now), restaurant.item_names()
