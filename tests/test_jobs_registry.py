"""The job registry (spec 011, data-model.md JobDescriptor/CallRequest, contracts/page-data.md)."""
from datetime import datetime
from pathlib import Path

import pytest

from order_agent.jobs.registry import CallRequest, JobDescriptor, JobRegistry
from order_agent.jobs.restaurant_order.job import RestaurantOrderJob
from order_agent.jobs.restaurant_order.page import restaurant_for_page
from order_agent.model.restaurant import GoalInput, list_restaurants

RESTAURANTS = Path(__file__).resolve().parent.parent / "restaurants"
NOW = datetime(2026, 12, 9, 19, 0)  # Karachi time, well before the 22:30-ish defaults


def _body(**over) -> dict:
    body = {"job_id": "restaurant_order", "choice_id": "bundu_khan",
            "fields": {"what": "BBQ for two", "budget_pkr": "2500", "avoid": ["chicken"], "deliver_by": "21:30"}}
    body.update(over)
    return body


def test_registry_lists_restaurant_order():
    registry = JobRegistry(RESTAURANTS)
    descriptors = registry.descriptors()
    assert [d.job_id for d in descriptors] == ["restaurant_order", "help_line", "talk_to_order"]  # Stage 2 (T082) adds the help line; spec 015 talk to order
    assert isinstance(descriptors[0], JobDescriptor)
    assert descriptors[0].title == "Order from a restaurant"
    assert registry.descriptor("restaurant_order") is descriptors[0]


def test_restaurant_page_data_matches_contract():
    entry = JobRegistry(RESTAURANTS).page_data(NOW)[0]  # Stage 2 (T082) adds the help line after it
    assert set(entry) == {"job_id", "title", "help", "choices", "fields", "defaults"}
    assert (entry["job_id"], entry["title"]) == ("restaurant_order", "Order from a restaurant")
    assert entry["help"] == "You play the restaurant. The agent calls to order."

    pages = [restaurant_for_page(r, NOW) for r in list_restaurants(RESTAURANTS)]
    assert [c["id"] for c in entry["choices"]] == [p["id"] for p in pages]
    for choice, page in zip(entry["choices"], pages):
        assert set(choice) == {"id", "name", "subtitle", "label", "sections", "facts"}
        assert (choice["name"], choice["subtitle"], choice["sections"]) == (page["name"], page["cuisine"], page["menu"])
        assert choice["label"] == ("Sample menu, not the restaurant's real menu or prices" if page["sample"] else "")
        assert [f["label"] for f in choice["facts"]] == ["Delivery fee", "Tax", "Minimum order", "Delivery time"]
        assert all(isinstance(f["value"], str) for f in choice["facts"])
        assert all(isinstance(i["price_pkr"], str) for s in choice["sections"] for i in s["items"])
        assert entry["defaults"][choice["id"]] == page["goal"]  # the page's own pre-fill, deliver_by from `now`
        assert isinstance(entry["defaults"][choice["id"]]["budget_pkr"], str)
    bundu = next(c for c in entry["choices"] if c["id"] == "bundu_khan")
    assert bundu["facts"] == [
        {"label": "Delivery fee", "value": "Rs 150"}, {"label": "Tax", "value": "Rs 250"},
        {"label": "Minimum order", "value": "Rs 1,000"}, {"label": "Delivery time", "value": "about 45 minutes"},
    ]

    fields = {f["name"]: f for f in entry["fields"]}
    assert list(fields) == ["what", "budget_pkr", "avoid", "deliver_by"]
    assert [f["type"] for f in entry["fields"]] == ["text", "number", "list", "time"]
    limits = {name: {type(m).__name__: m for m in info.metadata} for name, info in GoalInput.model_fields.items()}
    assert fields["what"]["max"] == limits["what"]["MaxLen"].max_length == 300
    assert fields["what"]["default_from"] == "choice"
    assert fields["budget_pkr"]["max"] == limits["budget_pkr"]["Le"].le == 100000
    assert fields["avoid"]["max_items"] == limits["avoid"]["MaxLen"].max_length == 10
    goal = {"what": "x", "budget_pkr": "1", "deliver_by": "22:00"}
    GoalInput.model_validate({**goal, "avoid": ["a" * fields["avoid"]["max_length"]]})  # the longest entry is valid
    with pytest.raises(ValueError):
        GoalInput.model_validate({**goal, "avoid": ["a" * (fields["avoid"]["max_length"] + 1)]})


def test_parse_request_returns_call_request():
    request = JobRegistry(RESTAURANTS).parse_request(_body(), NOW)
    assert request == CallRequest(
        job_id="restaurant_order", choice_id="bundu_khan",
        fields={"what": "BBQ for two", "budget_pkr": "2500", "avoid": ["chicken"], "deliver_by": "21:30"},
    )
    # without fields: the restaurant's ready-made goal, as POST /start does without one
    plain = JobRegistry(RESTAURANTS).parse_request(_body(fields=None), NOW)
    assert plain.fields["what"] and isinstance(plain.fields["budget_pkr"], str)


@pytest.mark.parametrize(
    "body,message",
    [
        ("not an object", "the call request must be an object with job_id, choice_id and fields"),
        (_body(job_id="pizza_delivery"), "unknown job: 'pizza_delivery'"),
        (_body(job_id=None), "the call request has no job_id"),
        (_body(choice_id=""), "the call request has no choice_id"),
        (_body(choice_id="nowhere"), "unknown restaurant: 'nowhere'"),
        (_body(fields=["x"]), "the goal must be an object with what, budget_pkr, avoid and deliver_by"),
        (_body(fields={"what": "", "budget_pkr": "2500", "avoid": [], "deliver_by": "21:30"}), "invalid goal: what"),
        (_body(fields={"what": "x", "budget_pkr": "200000", "avoid": [], "deliver_by": "21:30"}),
         "invalid goal: budget_pkr"),
        (_body(fields={"what": "x", "budget_pkr": "2500", "avoid": [], "deliver_by": "19:20"}),
         "That delivery time is too soon"),
    ],
)
def test_parse_request_errors_are_plain_value_errors(body, message):
    with pytest.raises(ValueError) as caught:
        JobRegistry(RESTAURANTS).parse_request(body, NOW)
    assert type(caught.value) is ValueError  # a plain message, not pydantic's ValidationError
    assert str(caught.value).startswith(message)


def test_create_builds_restaurant_job_for_request():
    registry = JobRegistry(RESTAURANTS)
    job = registry.create(registry.parse_request(_body(), NOW), NOW)
    assert isinstance(job, RestaurantOrderJob)
    brief = job.brief
    assert brief.menu_mode and brief.restaurant == "Bundu Khan"
    assert (brief.goal, str(brief.budget_pkr), brief.deliver_by.strftime("%H:%M")) == ("BBQ for two", "2500", "21:30")
    assert brief.never == {"chicken": ["chicken"]} and brief.call_time == NOW
    assert "malai boti" in job.stt_hint()  # the restaurant's menu names reach the Whisper hint, as on Pipecat
    with pytest.raises(ValueError, match="unknown job"):
        registry.create(CallRequest("pizza_delivery", "bundu_khan", {}), NOW)
