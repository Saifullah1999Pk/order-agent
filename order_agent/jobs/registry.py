"""The job registry: which jobs a call page offers, the data it shows before a call, and how a call request
becomes a job (spec 011, data-model.md JobDescriptor and CallRequest, contracts/page-data.md).

Framework-free like every job: a head asks the registry, the registry never imports a head or config. Adding a job
is one more descriptor here plus its package under jobs/.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from order_agent.controller.job import Job
from order_agent.jobs.help_line.job import HelpLineJob
from order_agent.jobs.restaurant_order.job import RestaurantOrderJob
from order_agent.jobs.restaurant_order.page import restaurant_for_page
from order_agent.jobs.restaurant_order.request import menu_request
from order_agent.jobs.restaurant_order.result import rupees
from order_agent.model.restaurant import GoalInput, Restaurant, brief_from_restaurant, list_restaurants


@dataclass(frozen=True)
class CallRequest:
    """One validated call request: the job, the page's choice (restaurant job: the restaurant id) and the job's
    own fields (restaurant job: the GoalInput fields as the page sends them, amounts as strings, times as HH:MM)."""

    job_id: str
    choice_id: str
    fields: dict = field(default_factory=dict)


@dataclass(frozen=True)
class JobDescriptor:
    """What the page and the heads know about one job.

    page_data(now) -> the pre-call panel (contracts/page-data.md); parse_request(body, now) -> CallRequest, or a
    plain ValueError; create(request, now, settings_view) -> the Job for one call. settings_view: the read-only
    settings a job may need (the restaurant job needs none; the help line: ``speaks_first``, ``reach_person``)."""

    job_id: str
    title: str
    help: str
    page_data: Callable[[datetime | None], dict]
    parse_request: Callable[[dict, datetime | None], CallRequest]
    create: Callable[[CallRequest, datetime, Mapping[str, Any] | None], Job]


# --- the restaurant order job

RESTAURANT_ORDER = "restaurant_order"
RESTAURANT_TITLE = "Order from a restaurant"
RESTAURANT_HELP = "You play the restaurant. The agent calls to order."
SAMPLE_LABEL = "Sample menu, not the restaurant's real menu or prices"  # the Pipecat page's wording

# The page's form, with the same limits as GoalInput (a test compares them).
RESTAURANT_FIELDS = (
    {"name": "what", "label": "What to order", "type": "text", "max": 300, "default_from": "choice"},
    {"name": "budget_pkr", "label": "Budget (Rs)", "type": "number", "max": 100000},
    {"name": "avoid", "label": "Avoid", "type": "list", "max_items": 10, "max_length": 40},
    {"name": "deliver_by", "label": "Deliver by", "type": "time"},
)


def _restaurant_choice(page: dict) -> dict:
    """One restaurant_for_page() entry as a generic page choice: its menu as sections, its fees as facts."""
    return {
        "id": page["id"],
        "name": page["name"],
        "subtitle": page["cuisine"],
        "label": SAMPLE_LABEL if page["sample"] else "",
        "sections": page["menu"],
        "facts": [
            {"label": "Delivery fee", "value": rupees(Decimal(page["delivery_fee_pkr"]))},
            {"label": "Tax", "value": rupees(Decimal(page["tax_pkr"]))},
            {"label": "Minimum order", "value": rupees(Decimal(page["minimum_order_pkr"]))},
            {"label": "Delivery time", "value": f"about {page['delivery_minutes']} minutes"},
        ],
    }


def _goal_fields(goal: GoalInput) -> dict:
    return {
        "what": goal.what,
        "budget_pkr": format(goal.budget_pkr, "f"),
        "avoid": list(goal.avoid),
        "deliver_by": goal.deliver_by.strftime("%H:%M"),
    }


class _RestaurantOrder:
    def __init__(self, restaurants_dir: Path) -> None:
        self.restaurants_dir = restaurants_dir

    def page_data(self, now: datetime | None = None) -> dict:
        pages = [restaurant_for_page(r, now) for r in list_restaurants(self.restaurants_dir)]
        return {
            "job_id": RESTAURANT_ORDER,
            "title": RESTAURANT_TITLE,
            "help": RESTAURANT_HELP,
            "choices": [_restaurant_choice(page) for page in pages],
            "fields": [dict(f) for f in RESTAURANT_FIELDS],
            "defaults": {page["id"]: page["goal"] for page in pages},
        }

    def parse_request(self, body: dict, now: datetime | None = None) -> CallRequest:
        """The restaurant and goal, checked by menu_request (its plain refusals, incl. a deliver-by too soon)."""
        choice_id = body.get("choice_id")
        if not isinstance(choice_id, str) or not choice_id:
            raise ValueError("the call request has no choice_id")
        restaurant, goal = menu_request({"restaurant_id": choice_id, "goal": body.get("fields")},
                                        self.restaurants_dir, now=now)
        return CallRequest(job_id=RESTAURANT_ORDER, choice_id=restaurant.id, fields=_goal_fields(goal))

    def create(self, request: CallRequest, now: datetime, settings_view: Mapping[str, Any] | None = None) -> Job:
        """The job for one call: a menu-mode brief for the restaurant and goal, its menu names as Whisper hints."""
        restaurant = self._restaurant(request.choice_id)
        goal = GoalInput.model_validate(request.fields)
        return RestaurantOrderJob(brief_from_restaurant(restaurant, goal, now), restaurant.item_names(), now=now)

    def _restaurant(self, restaurant_id: str) -> Restaurant:
        return _find_restaurant(self.restaurants_dir, restaurant_id)


def _find_restaurant(restaurants_dir: Path, restaurant_id: str) -> Restaurant:
    found = next((r for r in list_restaurants(restaurants_dir) if r.id == restaurant_id), None)
    if found is None:
        raise ValueError(f"unknown restaurant: {restaurant_id!r}")
    return found


# --- the restaurant help line (spec 011 Stage 2)

HELP_LINE = "help_line"
HELP_LINE_TITLE = "Restaurant help line"
HELP_LINE_HELP = "You call the restaurant and ask about its menu. The agent answers from the menu."


class _HelpLine:
    """Pick a restaurant, see its menu, press Call: the same choices as the restaurant job, no fields."""

    def __init__(self, restaurants_dir: Path) -> None:
        self.restaurants_dir = restaurants_dir

    def page_data(self, now: datetime | None = None) -> dict:
        choices = [_restaurant_choice(restaurant_for_page(r, now)) for r in list_restaurants(self.restaurants_dir)]
        return {
            "job_id": HELP_LINE,
            "title": HELP_LINE_TITLE,
            "help": HELP_LINE_HELP,
            "choices": choices,
            "fields": [],
            "defaults": {choice["id"]: {} for choice in choices},
        }

    def parse_request(self, body: dict, now: datetime | None = None) -> CallRequest:
        choice_id = body.get("choice_id")
        if not isinstance(choice_id, str) or not choice_id:
            raise ValueError("the call request has no choice_id")
        if body.get("fields") not in (None, {}):
            raise ValueError("the help line takes no fields")
        restaurant = _find_restaurant(self.restaurants_dir, choice_id)
        return CallRequest(job_id=HELP_LINE, choice_id=restaurant.id, fields={})

    def create(self, request: CallRequest, now: datetime, settings_view: Mapping[str, Any] | None = None) -> Job:
        """In the settings view: ``speaks_first``, the agent greets a caller who is waiting to be greeted; ``reach_person``,
        how the head connects a caller with a person (controller/job.py)."""
        view = settings_view or {}
        return HelpLineJob(_find_restaurant(self.restaurants_dir, request.choice_id),
                           speaks_first=bool(view.get("speaks_first")), reach_person=view.get("reach_person"))


# --- the registry


class JobRegistry:
    """Every job the call page offers, in the order it shows them."""

    def __init__(self, restaurants_dir: Path = Path("restaurants")) -> None:
        restaurant = _RestaurantOrder(Path(restaurants_dir))
        help_line = _HelpLine(Path(restaurants_dir))
        self._descriptors = (
            JobDescriptor(
                job_id=RESTAURANT_ORDER, title=RESTAURANT_TITLE, help=RESTAURANT_HELP,
                page_data=restaurant.page_data, parse_request=restaurant.parse_request, create=restaurant.create,
            ),
            JobDescriptor(
                job_id=HELP_LINE, title=HELP_LINE_TITLE, help=HELP_LINE_HELP,
                page_data=help_line.page_data, parse_request=help_line.parse_request, create=help_line.create,
            ),
        )

    def descriptors(self) -> tuple[JobDescriptor, ...]:
        return self._descriptors

    def descriptor(self, job_id: str) -> JobDescriptor:
        found = next((d for d in self._descriptors if d.job_id == job_id), None)
        if found is None:
            raise ValueError(f"unknown job: {job_id!r}")
        return found

    def page_data(self, now: datetime | None = None) -> list[dict]:
        """GET /api/livekit/jobs: each job's pre-call panel."""
        return [d.page_data(now) for d in self._descriptors]

    def parse_request(self, body: Any, now: datetime | None = None) -> CallRequest:
        """A join request {"job_id", "choice_id", "fields"} as a CallRequest; ValueError with a plain message when
        it is not valid (contracts/join-pass.md 400)."""
        if not isinstance(body, dict):
            raise ValueError("the call request must be an object with job_id, choice_id and fields")
        job_id = body.get("job_id")
        if not isinstance(job_id, str) or not job_id:
            raise ValueError("the call request has no job_id")
        return self.descriptor(job_id).parse_request(body, now)

    def create(self, request: CallRequest, now: datetime, settings_view: Mapping[str, Any] | None = None) -> Job:
        return self.descriptor(request.job_id).create(request, now, settings_view)
