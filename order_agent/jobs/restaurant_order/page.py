"""The restaurant job's page data: one restaurant as the call page reads it."""

from datetime import datetime

from order_agent.model.restaurant import Restaurant, suggested_deliver_by


def _money(value) -> str:
    """A Decimal amount as a plain string (no float rounding, no exponent)."""
    return format(value, "f")


def restaurant_for_page(restaurant: Restaurant, now: datetime | None = None) -> dict:
    """One restaurant as the page reads it: amounts as strings, deliver_by as HH:MM. With `now` (Karachi time),
    deliver_by is the page's pre-fill: the file's default, or a later time the restaurant can still meet."""
    goal = restaurant.goal
    deliver_by = goal.deliver_by if now is None else suggested_deliver_by(restaurant, now)
    return {
        "id": restaurant.id,
        "name": restaurant.name,
        "cuisine": restaurant.cuisine,
        "sample": restaurant.sample,
        "menu": [
            {
                "name": section.name,
                "items": [{"name": item.name, "price_pkr": _money(item.price_pkr)} for item in section.items],
            }
            for section in restaurant.menu
        ],
        "delivery_fee_pkr": _money(restaurant.delivery_fee_pkr),
        "tax_pkr": _money(restaurant.tax_pkr),
        "minimum_order_pkr": _money(restaurant.minimum_order_pkr),
        "delivery_minutes": restaurant.delivery_minutes,
        "goal": {
            "what": goal.what,
            "budget_pkr": _money(goal.budget_pkr),
            "avoid": list(goal.avoid),
            "deliver_by": deliver_by.strftime("%H:%M"),
        },
    }
