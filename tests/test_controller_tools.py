from decimal import Decimal

import pytest

from order_agent.jobs.restaurant_order.dispatcher import ToolDispatcher
from order_agent.controller.tools import ToolOutcome
from order_agent.model.rules import OrderSession


@pytest.fixture
def session(brief):
    return OrderSession(brief, brief.call_time)


@pytest.fixture
def dispatcher(session):
    return ToolDispatcher(session)


def test_tool_outcome_defaults_and_payload():
    outcome = ToolOutcome(ok=True, message="done")
    assert outcome.run_llm is True and outcome.ended is False
    assert outcome.as_payload() == {"ok": True, "message": "done"}


async def test_add_item_valid(dispatcher, session):
    outcome = await dispatcher.dispatch("add_item", {"name": "chicken biryani", "quantity": 2, "unit_price_pkr": 900})
    assert isinstance(outcome, ToolOutcome)
    assert outcome.ok is True
    assert outcome.run_llm is True and outcome.ended is False
    assert session.cart_total() == Decimal("1800")


async def test_add_item_price_optional(dispatcher, session):
    outcome = await dispatcher.dispatch("add_item", {"name": "chicken biryani", "quantity": 2})
    assert outcome.ok is True
    assert len(session.events) == 1


@pytest.mark.parametrize("name", [None, "", "   ", 5])
async def test_missing_or_blank_text(dispatcher, session, name):
    args = {"quantity": 1} if name is None else {"name": name, "quantity": 1}
    outcome = await dispatcher.dispatch("add_item", args)
    assert outcome.ok is False
    assert outcome.message == "Refused: Missing or invalid 'name': it must be non-empty text."
    assert session.events == []


@pytest.mark.parametrize("tool,args", [("remove_item", {}), ("set_price", {"unit_price_pkr": 900})])
async def test_missing_name_refused_for_other_tools(dispatcher, session, tool, args):
    outcome = await dispatcher.dispatch(tool, args)
    assert outcome.ok is False
    assert outcome.message == "Refused: Missing or invalid 'name': it must be non-empty text."


async def test_non_number_money(dispatcher, session):
    outcome = await dispatcher.dispatch(
        "add_item", {"name": "chicken biryani", "quantity": 2, "unit_price_pkr": "twelve hundred"}
    )
    assert outcome.ok is False
    assert outcome.message == "Refused: 'unit_price_pkr' must be a plain number such as 1200, not 'twelve hundred'."
    assert session.events == []


@pytest.mark.parametrize("value", [True, [900], float("nan")])
async def test_bad_money_values(dispatcher, session, value):
    outcome = await dispatcher.dispatch("set_price", {"name": "x", "unit_price_pkr": value})
    assert outcome.ok is False and outcome.message.startswith("Refused: ")
    assert session.events == []


async def test_bool_money_message(dispatcher):
    outcome = await dispatcher.dispatch("set_minimum_order", {"minimum_pkr": True})
    assert outcome.message == "Refused: Missing or invalid 'minimum_pkr': it must be a number. Ask the restaurant to repeat it."


async def test_missing_money(dispatcher):
    # set_fees no longer requires both fees (FR-014), so a required money argument elsewhere is used.
    outcome = await dispatcher.dispatch("set_minimum_order", {})
    assert outcome.ok is False
    assert "Missing or invalid 'minimum_pkr'" in outcome.message


async def test_whole_number_float_ok_fraction_refused(dispatcher, session):
    ok = await dispatcher.dispatch("add_item", {"name": "chicken biryani", "quantity": 1.0, "unit_price_pkr": 900})
    assert ok.ok is True
    bad = await dispatcher.dispatch("add_item", {"name": "chicken biryani", "quantity": 2.5, "unit_price_pkr": 900})
    assert bad.ok is False
    assert bad.message == "Refused: 'quantity' must be a whole number, not 2.5."
    assert len(session.events) == 1


async def test_quantity_missing_or_bool(dispatcher):
    for args in ({"name": "x"}, {"name": "x", "quantity": True}):
        outcome = await dispatcher.dispatch("add_item", args)
        assert outcome.message == "Refused: Missing or invalid 'quantity': it must be a whole number."


async def test_bad_flag(dispatcher, session):
    outcome = await dispatcher.dispatch(
        "add_item", {"name": "chicken biryani", "quantity": 1, "unit_price_pkr": 900, "price_corrected": "maybe"}
    )
    assert outcome.ok is False
    assert outcome.message == "Refused: 'price_corrected' must be true or false."
    assert session.events == []


async def test_flag_reaches_session(dispatcher, session):
    await dispatcher.dispatch("add_item", {"name": "chicken biryani", "quantity": 1, "unit_price_pkr": 900})
    refused = await dispatcher.dispatch("add_item", {"name": "chicken biryani", "quantity": 1, "unit_price_pkr": 950})
    assert refused.ok is False and "price_corrected=true" in refused.message
    ok = await dispatcher.dispatch(
        "add_item", {"name": "chicken biryani", "quantity": 1, "unit_price_pkr": 950, "price_corrected": "true"}
    )
    assert ok.ok is True
    assert session.events[-1].args["price_corrected"] is True


async def test_other_tools_delegate(dispatcher, session):
    await dispatcher.dispatch("add_item", {"name": "chicken biryani", "quantity": 2, "unit_price_pkr": 900})
    assert (await dispatcher.dispatch("set_minimum_order", {"minimum_pkr": 1000})).ok is True
    assert (await dispatcher.dispatch("set_fees", {"delivery_fee_pkr": 100, "tax_pkr": "50.5"})).ok is True
    assert session.tax_pkr == Decimal("50.5")
    assert (await dispatcher.dispatch("set_price", {"name": "chicken biryani", "unit_price_pkr": 900})).ok is True
    assert (await dispatcher.dispatch("remove_item", {"name": "chicken biryani"})).ok is True
    bad = await dispatcher.dispatch("confirm_order", {"quoted_total_pkr": "lots", "delivery_minutes": 30})
    assert bad.ok is False
    assert bad.message == "Refused: 'quoted_total_pkr' must be a plain number such as 1200, not 'lots'."


async def test_confirm_order_valid_matches_session(dispatcher, brief):
    twin = OrderSession(brief, brief.call_time)
    for target in (dispatcher.session, twin):
        target.add_item("chicken biryani", 2, Decimal("900"))
    outcome = await dispatcher.dispatch("confirm_order", {"quoted_total_pkr": 1800, "delivery_minutes": 30})
    expected = twin.confirm_order(Decimal("1800"), 30)
    assert (outcome.ok, outcome.message) == (expected.ok, expected.message)


async def test_end_call_success_stops_llm_and_marks_ended(dispatcher):
    outcome = await dispatcher.dispatch("end_call", {"outcome": "not_ordered", "reason": "sold out"})
    assert outcome.ok is True
    assert outcome.run_llm is False and outcome.ended is True


async def test_end_call_refused_keeps_llm_running(dispatcher):
    outcome = await dispatcher.dispatch("end_call", {"outcome": "ordered", "reason": "done"})
    assert outcome.ok is False
    assert outcome.run_llm is True and outcome.ended is False


async def test_end_call_blank_reason_refused(dispatcher):
    outcome = await dispatcher.dispatch("end_call", {"outcome": "not_ordered", "reason": " "})
    assert outcome.message == "Refused: Missing or invalid 'reason': it must be non-empty text."
    assert outcome.run_llm is True and outcome.ended is False


@pytest.mark.parametrize("bad", ["not a dict", 5, ["a"]])
@pytest.mark.parametrize(
    "tool",
    ["add_item", "set_price", "remove_item", "set_fees", "set_minimum_order", "confirm_order", "end_call"],
)
async def test_non_dict_arguments_get_one_refusal(dispatcher, session, tool, bad):
    outcome = await dispatcher.dispatch(tool, bad)
    assert outcome.ok is False
    assert outcome.message.startswith("Refused: could not read the arguments (")
    assert session.items == []


async def test_none_arguments_refused_without_raising(dispatcher):
    for tool in ("add_item", "end_call"):
        outcome = await dispatcher.dispatch(tool, None)
        assert outcome.ok is False and outcome.message.startswith("Refused:")


async def test_unknown_tool_refused(dispatcher):
    outcome = await dispatcher.dispatch("launch_missiles", {})
    assert outcome.ok is False and outcome.message.startswith("Refused:")
    assert "launch_missiles" in outcome.message


async def test_session_exception_becomes_refusal(dispatcher, session, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(session, "add_item", boom)
    outcome = await ToolDispatcher(session).dispatch("add_item", {"name": "x", "quantity": 1})
    assert outcome.ok is False
    assert outcome.message == "Refused: internal error (kaboom). Try again or end the call."


async def test_end_call_session_exception_becomes_refusal(session, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(session, "end", boom)
    outcome = await ToolDispatcher(session).dispatch("end_call", {"outcome": "not_ordered", "reason": "x"})
    assert outcome.ok is False and outcome.run_llm is True and outcome.ended is False
    assert outcome.message == "Refused: internal error (kaboom)."


async def _cart_two_biryani(dispatcher):
    dispatcher.session.add_item("chicken biryani", 2, Decimal("900"))


async def test_restaurant_items_reach_the_session(dispatcher, session):
    await _cart_two_biryani(dispatcher)
    args = {"quoted_total_pkr": 1800, "delivery_minutes": 30}
    bad = await dispatcher.dispatch("confirm_order", {**args, "restaurant_items": [{"name": "chicken biryani", "quantity": 3}]})
    assert not bad.ok and "chicken biryani: restaurant 3, order 2" in bad.message
    assert session.events[-1].args["restaurant_items"] == [("chicken biryani", 3)]
    ok = await dispatcher.dispatch("confirm_order", {**args, "restaurant_items": [{"name": "chicken biryani", "quantity": 2.0}]})
    assert ok.ok, ok.message


async def test_restaurant_items_null_or_absent_is_as_before(dispatcher, session):
    await _cart_two_biryani(dispatcher)
    out = await dispatcher.dispatch("confirm_order", {"quoted_total_pkr": 1800, "delivery_minutes": 30, "restaurant_items": None})
    assert out.ok
    assert "restaurant_items" not in session.events[-1].args


@pytest.mark.parametrize(
    "bad",
    [
        "chicken biryani",
        {"name": "chicken biryani", "quantity": 2},
        [["chicken biryani", 2]],
        [{"quantity": 2}],
        [{"name": "chicken biryani"}],
        [{"name": "  ", "quantity": 2}],
        [{"name": "chicken biryani", "quantity": 0}],
        [{"name": "chicken biryani", "quantity": -1}],
        [{"name": "chicken biryani", "quantity": 1.5}],
        [{"name": "chicken biryani", "quantity": "2"}],
        [{"name": "chicken biryani", "quantity": True}],
    ],
)
async def test_malformed_restaurant_items_one_refusal_session_untouched(dispatcher, session, bad):
    await _cart_two_biryani(dispatcher)
    before = len(session.events)
    out = await dispatcher.dispatch("confirm_order", {"quoted_total_pkr": 1800, "delivery_minutes": 30, "restaurant_items": bad})
    assert not out.ok
    assert out.message == "Refused: restaurant_items must be a list of {name, quantity} with whole-number quantities of at least 1."
    assert len(session.events) == before and session.state == "open"


MENU = ("We have chicken tikka boti nine hundred, seekh kabab eight hundred, naan fifty and raita one hundred")


@pytest.fixture
def menu_session(make_brief):
    s = OrderSession(make_brief(wanted=[], goal="BBQ dinner for two", budget_pkr=Decimal("3000")), make_brief().call_time,
                     listen=True)
    s.agent_said("What do you have in BBQ, and the prices?")
    s.hear(MENU)
    s.hear("No delivery fee, no tax and no minimum order.")
    assert s.set_fees(Decimal("0"), Decimal("0")).ok and s.set_minimum_order(Decimal("0")).ok  # a live plan needs them
    return s


async def test_dispatch_plan_order(menu_session, monkeypatch):
    from order_agent.model.planning import PlanLine

    seen = []
    real = menu_session.plan_order
    monkeypatch.setattr(menu_session, "plan_order", lambda lines: seen.append(lines) or real(lines))
    dispatcher = ToolDispatcher(menu_session)
    outcome = await dispatcher.dispatch("plan_order", {"items": [
        {"name": "chicken tikka boti", "quantity": 2.0, "unit_price_pkr": "900", "substitutes": ["seekh kabab"]},
        {"name": "naan", "quantity": 4, "unit_price_pkr": None},
        {"name": "raita", "quantity": 1, "optional": "true"},
    ]})
    assert seen == [[PlanLine("chicken tikka boti", 2, Decimal("900"), substitutes=("seekh kabab",)),
                     PlanLine("naan", 4), PlanLine("raita", 1, optional=True)]]
    assert type(seen[0][0].quantity) is int and type(seen[0][0].substitutes) is tuple
    # a live plan needs every price (2026-12-10); with them it is accepted
    assert not outcome.ok and outcome.message.startswith("Refused: ask the restaurant the price of naan and raita first")
    outcome = await dispatcher.dispatch("plan_order", {"items": [
        {"name": "chicken tikka boti", "quantity": 2.0, "unit_price_pkr": "900", "substitutes": ["seekh kabab"]},
        {"name": "naan", "quantity": 4, "unit_price_pkr": 50},
        {"name": "raita", "quantity": 1, "unit_price_pkr": 100, "optional": "true"},
    ]})
    assert outcome.ok, outcome.message
    assert menu_session.planned
    assert [(ln.item, ln.quantity) for ln in menu_session.brief.wanted] == [
        ("chicken tikka boti", 2), ("naan", 4), ("raita", 1)]


@pytest.mark.parametrize("args,message", [
    (None, "Refused: 'items' must be a list of items, each with a name and a quantity."),
    ({}, "Refused: 'items' must be a list of items, each with a name and a quantity."),
    ({"items": "naan"}, "Refused: 'items' must be a list of items, each with a name and a quantity."),
    ({"items": {"name": "naan", "quantity": 2}}, "Refused: 'items' must be a list of items, each with a name and a quantity."),
    ({"items": ["naan"]}, "Refused: 'items' must be a list of items, each with a name and a quantity."),
    ({"items": [{"name": "naan", "quantity": 2.5}]}, "Refused: 'quantity' must be a whole number, not 2.5."),
    ({"items": [{"name": "naan", "quantity": "2"}]}, "Refused: Missing or invalid 'quantity': it must be a whole number."),
    ({"items": [{"quantity": 2}]}, "Refused: Missing or invalid 'name': it must be non-empty text."),
    ({"items": [{"name": "naan", "quantity": 2, "unit_price_pkr": "fifty"}]},
     "Refused: 'unit_price_pkr' must be a plain number such as 1200, not 'fifty'."),
    ({"items": [{"name": "naan", "quantity": 2, "optional": "maybe"}]}, "Refused: 'optional' must be true or false."),
    ({"items": [{"name": "naan", "quantity": 2, "substitutes": "raita"}]},
     "Refused: the substitutes of 'naan' must be a list of item names, or left out."),
    ({"items": [{"name": "naan", "quantity": 2, "substitutes": ["raita", 5]}]},
     "Refused: the substitutes of 'naan' must be a list of item names, or left out."),
    ({"items": [{"name": "naan", "quantity": 2, "substitutes": ["  "]}]},
     "Refused: the substitutes of 'naan' must be a list of item names, or left out."),
])
async def test_dispatch_plan_bad_items(menu_session, args, message):
    brief, events = menu_session.brief, list(menu_session.events)
    outcome = await ToolDispatcher(menu_session).dispatch("plan_order", args)
    assert outcome.ok is False
    assert outcome.message == message
    assert menu_session.brief is brief and menu_session.events == events and not menu_session.planned


@pytest.mark.parametrize("args", [{}, {"delivery_minutes": None}])
async def test_a_missing_delivery_time_is_refused_with_what_to_ask(dispatcher, session, args):
    await _cart_two_biryani(dispatcher)
    out = await dispatcher.dispatch("confirm_order", {"quoted_total_pkr": 1800, **args})
    assert not out.ok
    assert "Ask them how long delivery will take" in out.message
    assert session.state == "open"
    assert session.events[-1].tool == "confirm_order"  # it is in the report like any other refusal
