"""Each call's brief: from the page's /start body (a restaurant and a goal), or today's brief file without one."""

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from order_agent.config import Settings
from order_agent.jobs.restaurant_order.request import menu_request  # moved there; re-exported here
from order_agent.model.brief import OrderBrief, load_brief
from order_agent.model.restaurant import brief_from_restaurant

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
