"""The call page at /: a person plays the restaurant on a voice call with the agent (the bot is the customer).

Three routes on the Pipecat runner's FastAPI app, added by bot.serve() before the runner's main():
- GET /                 the page (index.html). Registered before main() adds its own / redirect to /client/,
                        so this one wins (routes match in registration order);
- GET /page/{name}      the page's files (index.html, app.js, style.css, and the vendored Pipecat JS client in
                        page/vendor/ with its notices), nothing else;
- GET /api/restaurants  the restaurants for the page: menu (for the person playing staff), fees and the
                        ready-made goal (its deliver_by moved later when the file's default is too soon).
The developer client stays at /client/ (nothing here is under /client).

The endpoints are plain ASGI callables (no FastAPI/Starlette import, per the voice head's import rules); a
Starlette Route runs an endpoint that is not a function as an ASGI app.
"""

import json
from datetime import datetime
from pathlib import Path

from loguru import logger

from order_agent.heads.voice.call_request import karachi_now
from order_agent.model.restaurant import Restaurant, list_restaurants, suggested_deliver_by

PAGE_DIR = Path(__file__).resolve().parent / "page"

_PAGE_FILES = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
    # Pipecat's JS client (client-js 1.16.0, small-webrtc-transport 1.11.2) as single-file ES modules, served
    # from here rather than a CDN; vendor/LICENSES.txt says where they come from.
    "vendor/client-js.mjs": "text/javascript; charset=utf-8",
    "vendor/small-webrtc-transport.mjs": "text/javascript; charset=utf-8",
    "vendor/LICENSES.txt": "text/plain; charset=utf-8",
}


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


_NO_CACHE = b"no-cache"
_IMMUTABLE = b"public, max-age=31536000, immutable"  # the pinned vendor files never change under one name


async def _respond(scope, send, status: int, content_type: str, body: bytes, cache: bytes = _NO_CACHE) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", content_type.encode("ascii")),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", cache),
                (b"x-content-type-options", b"nosniff"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": b"" if scope.get("method") == "HEAD" else body})


async def _respond_json(scope, send, status: int, data) -> None:
    await _respond(scope, send, status, "application/json", json.dumps(data).encode("utf-8"))


class PageFile:
    """ASGI endpoint for the page's own files: the fixed name given, or the route's {name} (only the names in
    _PAGE_FILES; anything else is 404, so no path can reach other files)."""

    def __init__(self, name: str | None = None) -> None:
        self.name = name

    async def __call__(self, scope, receive, send) -> None:
        name = self.name or scope.get("path_params", {}).get("name", "")
        content_type = _PAGE_FILES.get(name)
        if content_type is None:
            await _respond(scope, send, 404, "text/plain; charset=utf-8", b"Not found")
            return
        cache = _IMMUTABLE if name.startswith("vendor/") else _NO_CACHE
        await _respond(scope, send, 200, content_type, (PAGE_DIR / name).read_bytes(), cache)


class RestaurantsApi:
    """ASGI endpoint for GET /api/restaurants: a JSON list, sorted by name (list_restaurants' order)."""

    def __init__(self, restaurants_dir: Path, clock=karachi_now) -> None:
        self.restaurants_dir = restaurants_dir
        self.clock = clock

    async def __call__(self, scope, receive, send) -> None:
        try:
            restaurants = list_restaurants(self.restaurants_dir)
        except ValueError as exc:  # a broken restaurant file: say so plainly, log the detail
            logger.error(f"Restaurants not loaded: {exc}")
            await _respond_json(
                scope, send, 500, {"error": "restaurants_unavailable", "message": "The restaurants could not be loaded"}
            )
            return
        now = self.clock()
        await _respond_json(scope, send, 200, [restaurant_for_page(r, now) for r in restaurants])


def register_page(app, restaurants_dir: Path = Path("restaurants"), clock=karachi_now) -> None:
    """Add the call page's routes to a FastAPI app (the Pipecat runner's), once; call before the runner's
    main() so GET / is ours rather than its redirect to /client/."""
    if any(isinstance(getattr(route, "endpoint", None), PageFile) for route in app.router.routes):
        return
    app.router.add_route("/", PageFile("index.html"), methods=["GET"], include_in_schema=False)
    app.router.add_route("/page/{name:path}", PageFile(), methods=["GET"], include_in_schema=False)
    app.router.add_route("/api/restaurants", RestaurantsApi(restaurants_dir, clock), methods=["GET"], include_in_schema=False)
