"""The restaurant order job's call request: which restaurant and goal a page (or POST /start) asks for."""

from datetime import datetime
from pathlib import Path

from order_agent.model.restaurant import GoalInput, Restaurant, list_restaurants, too_soon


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
