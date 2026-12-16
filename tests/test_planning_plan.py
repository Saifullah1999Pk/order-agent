"""plan_order: in menu mode the agent turns what the restaurant said into its order (Task 4)."""

from datetime import datetime
from decimal import Decimal

from order_agent.model.brief import WantedLine
from order_agent.model.planning import PlanLine
from order_agent.model.rules import OrderSession

NOW = datetime(2026, 11, 23, 19, 30)
MENU = ("We have chicken tikka boti nine hundred, seekh kabab eight hundred, beef seekh kababs seven hundred, "
        "naan fifty and raita one hundred")
PLAN_FIRST = "Make a plan first: ask what they have, then call plan_order."


def _menu_session(make_brief, listen: bool = True, budget: str = "2500") -> OrderSession:
    s = OrderSession(make_brief(wanted=[], goal="BBQ dinner for two", budget_pkr=Decimal(budget)), NOW, listen=listen)
    s.agent_said("What do you have in BBQ, and the prices?")
    s.hear(MENU)
    return s


def _no_charges(s: OrderSession) -> OrderSession:
    """A live plan needs the delivery fee, tax and minimum order known first (2026-12-10): here, none of them."""
    s.hear("No delivery fee, no tax and no minimum order.")
    assert s.set_fees(Decimal("0"), Decimal("0")).ok and s.set_minimum_order(Decimal("0")).ok
    return s


def _wanted(s: OrderSession) -> list[tuple[str, int, bool, list[str]]]:
    return [(ln.item, ln.quantity, ln.optional, ln.substitutes) for ln in s.brief.wanted]


def test_plan_accepted_sets_wanted(make_brief):
    s = _no_charges(_menu_session(make_brief))
    assert not s.planned
    result = s.plan_order([PlanLine("chicken tikka boti", 2, Decimal("900"), substitutes=("seekh kabab",)),
                           PlanLine("naan", 4, Decimal("50")), PlanLine("raita", 1, Decimal("100"), optional=True)])
    assert result.ok, result.message
    assert result.message == ("Plan accepted. Your order is now: 2 x chicken tikka boti, 4 x naan (optional: 1 x raita). "
                              "Add with add_item: 2 x chicken tikka boti, 4 x naan, 1 x raita (optional). "
                              "Say your whole order to the restaurant once.")
    assert s.planned and s.brief.menu_mode
    assert _wanted(s) == [("chicken tikka boti", 2, False, ["seekh kabab"]), ("naan", 4, False, []),
                          ("raita", 1, True, [])]
    assert s.events[-1].tool == "plan_order" and s.events[-1].ok
    assert s.events[-1].args["items"][0] == {"name": "chicken tikka boti", "quantity": 2, "unit_price_pkr": Decimal("900"),
                                             "optional": False, "substitutes": ["seekh kabab"]}
    # the plan's price is in the price lock, as add_item would have locked it
    added = s.add_item("chicken tikka boti", 2)
    assert added.ok and "at 900 PKR each" in added.message


def test_plan_refused_outside_menu_mode(brief):
    s = OrderSession(brief, NOW)
    result = s.plan_order([PlanLine("chicken biryani", 2)])
    assert not result.ok
    assert "Your order is already fixed by your brief." in result.message
    assert s.brief is brief and not s.planned
    assert s.events[-1].tool == "plan_order" and not s.events[-1].ok


def test_quantity_cap(make_brief):
    for quantity in (0, 11):
        s = _menu_session(make_brief)
        result = s.plan_order([PlanLine("naan", quantity)])
        assert not result.ok, quantity
        assert "1 to 10" in result.message
        assert not s.planned and s.brief.wanted == []
    s = _no_charges(_menu_session(make_brief))
    assert s.plan_order([PlanLine("naan", 10, Decimal("50"))]).ok


def test_avoid_word_in_item_name(make_brief):
    s = _menu_session(make_brief)
    result = s.plan_order([PlanLine("Beef Seekh Kababs", 2)])
    assert not result.ok
    assert "'beef'" in result.message
    assert not s.planned
    # a substitute breaking the rule is refused too
    result = s.plan_order([PlanLine("seekh kabab", 2, substitutes=("beef seekh kabab",))])
    assert not result.ok and "'beef'" in result.message


def test_unheard_price_refused(make_brief):
    s = _menu_session(make_brief)
    result = s.plan_order([PlanLine("seekh kabab", 1, Decimal("750"))])
    assert not result.ok
    assert "has not said 750" in result.message
    assert not s.planned


def test_unheard_dish_refused(make_brief):
    s = _menu_session(make_brief)
    result = s.plan_order([PlanLine("mutton karahi", 1)])
    assert not result.ok
    assert "'mutton karahi' has not been offered by the restaurant. Ask what they have first." in result.message
    result = s.plan_order([PlanLine("chicken tikka", 1)])
    assert not result.ok
    assert "Use the name as the restaurant said it: 'chicken tikka boti'." in result.message
    result = s.plan_order([PlanLine("naan", 2, substitutes=("roti",))])
    assert not result.ok and "'roti' has not been offered" in result.message


def test_dish_affirmed_after_asking_can_be_planned(make_brief):
    s = _no_charges(_menu_session(make_brief))
    s.agent_said("Do you have chicken karahi?")
    s.hear("Yes, nine hundred, how many?")
    assert s.plan_order([PlanLine("chicken karahi", 1, Decimal("900"))]).ok


def test_empty_duplicate_and_all_optional_plans_refused(make_brief):
    s = _menu_session(make_brief)
    assert not s.plan_order([]).ok
    result = s.plan_order([PlanLine("naan", 2), PlanLine("Naans", 1)])
    assert not result.ok and "twice" in result.message
    result = s.plan_order([PlanLine("raita", 1, optional=True)])
    assert not result.ok and "optional" in result.message
    assert not s.planned
    assert [e.ok for e in s.events] == [False, False, False]


def test_plan_over_budget_when_all_priced(make_brief):
    s = _no_charges(_menu_session(make_brief))
    result = s.plan_order([PlanLine("chicken tikka boti", 2, Decimal("900")), PlanLine("seekh kabab", 1, Decimal("800"))])
    assert not result.ok
    assert ("Plan costs Rs 2600 with the delivery fee and tax (Rs 0); your budget is Rs 2500. A plan can still change: lower a "
            "quantity first, then swap or drop an item; only if nothing they offered fits your budget, ask the restaurant once, exactly: \"Do you have "
            "anything without seafood or beef, or anything cheaper?\" and wait for their answer.") in result.message
    # (the goodbye comes once that was answered: live call 20261214-073952 gave up without asking)
    assert not s.planned
    # optional lines count too (2026-12-10): dropped after the order was said, they confused the restaurant
    result = s.plan_order([PlanLine("chicken tikka boti", 2, Decimal("900")),
                           PlanLine("raita", 10, Decimal("100"), optional=True)])
    assert not result.ok and "Drop raita or choose cheaper items." in result.message
    result = s.plan_order([PlanLine("chicken tikka boti", 2, Decimal("900")),
                           PlanLine("raita", 7, Decimal("100"), optional=True)])
    assert result.ok, result.message


def test_partly_priced_plan_checks_its_priced_lines(make_brief):
    """A session that does not listen may still plan unpriced lines (a live one may not: test_menu_prices_first)."""
    s = _menu_session(make_brief, listen=False)
    result = s.plan_order([PlanLine("chicken tikka boti", 2, Decimal("900")), PlanLine("seekh kabab", 1)])
    assert result.ok, result.message  # 1800 priced, within 2500; the unpriced kabab is not guessed
    s = _menu_session(make_brief, listen=False, budget="1500")
    result = s.plan_order([PlanLine("chicken tikka boti", 2, Decimal("900")), PlanLine("naan", 4)])
    assert not result.ok
    assert "Plan costs Rs 1800 before fees; your budget is Rs 1500. Choose fewer or cheaper items." in result.message
    assert not s.planned
    assert s.plan_order([PlanLine("chicken tikka boti", 1), PlanLine("naan", 4)]).ok
    assert "no price recorded" in s.add_item("chicken tikka boti", 1).message  # the refused plan locked nothing


def test_cart_tools_wait_for_plan(make_brief):
    s = _menu_session(make_brief)
    for result in (s.add_item("naan", 2, Decimal("50")), s.set_price("naan", Decimal("50")), s.remove_item("naan"),
                   s.confirm_order(Decimal("100"), 45)):
        assert not result.ok
        assert PLAN_FIRST in result.message
    assert [e.tool for e in s.events] == ["add_item", "set_price", "remove_item", "confirm_order"]
    assert s.items == []


def test_fees_allowed_before_plan(make_brief):
    s = _menu_session(make_brief)
    s.hear("Delivery fee is one fifty, no tax, and the minimum order is one thousand")
    assert s.set_fees(Decimal("150"), Decimal("0")).ok
    minimum = s.set_minimum_order(Decimal("1000"))
    assert minimum.ok
    assert "not_ordered" not in minimum.message  # nothing is planned yet, so nothing is short of the minimum
    assert s.end("not_ordered", "nothing fitted the goal").ok


def test_replan_drops_old_cart_items(make_brief):
    s = _no_charges(_menu_session(make_brief))
    assert s.plan_order([PlanLine("chicken tikka boti", 2, Decimal("900")), PlanLine("naan", 4, Decimal("50"))]).ok
    assert s.add_item("chicken tikka boti", 2).ok
    assert s.add_item("naan", 4, Decimal("50")).ok
    result = s.plan_order([PlanLine("seekh kabab", 2, Decimal("800")), PlanLine("naan", 4, Decimal("50"))])
    assert result.ok, result.message
    assert "chicken tikka boti" in result.message.split("Say your whole order to the restaurant once.")[1]  # told it was removed
    assert [i.name for i in s.items] == ["naan"]
    assert _wanted(s) == [("seekh kabab", 2, False, []), ("naan", 4, False, [])]
    assert s.missing_lines() == ["seekh kabab: need 2, have 0"]


def test_no_replan_after_confirm(make_brief):
    s = _menu_session(make_brief, listen=False)
    assert s.plan_order([PlanLine("chicken tikka boti", 2, Decimal("900"))]).ok
    assert s.add_item("chicken tikka boti", 2).ok
    assert s.set_fees(Decimal("150"), Decimal("0")).ok
    assert s.confirm_order(Decimal("1950"), 45).ok
    result = s.plan_order([PlanLine("seekh kabab", 2)])
    assert not result.ok
    assert result.message.startswith("Refused: the order is already confirmed")
    assert _wanted(s) == [("chicken tikka boti", 2, False, [])]


def test_after_plan_add_item_works_as_today(make_brief):
    """Mirrors test_rules_confirm.test_optional_line_may_be_missing: add, fees, confirm, end ordered."""
    s = _menu_session(make_brief, listen=False)
    assert s.plan_order([PlanLine("chicken tikka boti", 2, Decimal("900")), PlanLine("raita", 1, optional=True)]).ok
    assert s.add_item("chicken tikka boti", 2).ok
    assert not s.add_item("seekh kabab", 1, Decimal("800")).ok  # not in the plan
    assert s.set_fees(Decimal("150"), Decimal("0")).ok
    result = s.confirm_order(Decimal("1950"), 45)
    assert result.ok, result.message
    assert s.delivery_eta == datetime(2026, 11, 23, 20, 15)
    assert s.end("ordered", "confirmed").ok
    assert s.state == "ended"


def test_replan_lowers_cart_quantity(make_brief):
    s = _menu_session(make_brief, listen=False)
    assert s.plan_order([PlanLine("seekh kabab", 3, Decimal("800"))]).ok
    assert s.add_item("seekh kabab", 3).ok
    result = s.plan_order([PlanLine("seekh kabab", 2)])
    assert result.ok, result.message
    assert "2 x seekh kabab" in result.message.split("Say your whole order to the restaurant once.")[1]  # told it was lowered
    assert [(i.name, i.quantity, i.unit_price_pkr) for i in s.items] == [("seekh kabab", 2, Decimal("800"))]
    assert s.set_fees(Decimal("150"), Decimal("0")).ok
    confirmed = s.confirm_order(Decimal("1750"), 45)
    assert confirmed.ok, confirmed.message


def test_non_string_substitutes_refused(make_brief):
    s = _menu_session(make_brief)
    for substitutes in ((5,), "naan", None):
        result = s.plan_order([PlanLine("seekh kabab", 1, substitutes=substitutes)])
        assert not result.ok, substitutes
        assert "substitutes" in result.message
    assert not s.planned


def test_replan_lowering_a_substitute_to_zero_is_reported_as_lowered(make_brief):
    s = _menu_session(make_brief, listen=False)
    assert s.plan_order([PlanLine("chicken tikka boti", 2, Decimal("900"), substitutes=("seekh kabab",))]).ok
    assert s.add_item("chicken tikka boti", 1).ok
    assert s.add_item("seekh kabab", 1, Decimal("800")).ok
    result = s.plan_order([PlanLine("chicken tikka boti", 1, substitutes=("seekh kabab",))])
    assert result.ok, result.message
    assert "no longer in your plan" not in result.message
    assert "Lowered in the cart to match your plan: 0 x seekh kabab." in result.message
    assert [(i.name, i.quantity) for i in s.items] == [("chicken tikka boti", 1)]


def test_replan_keeps_a_minimum_order_top_up(make_brief):
    s = _menu_session(make_brief, listen=False)
    assert s.plan_order([PlanLine("seekh kabab", 2, Decimal("800"))]).ok
    assert s.set_minimum_order(Decimal("2400")).ok
    assert s.add_item("seekh kabab", 3).ok  # one more than planned, for the minimum
    result = s.plan_order([PlanLine("seekh kabab", 2), PlanLine("raita", 1, optional=True)])
    assert result.ok, result.message
    assert "Lowered" not in result.message
    assert [(i.name, i.quantity) for i in s.items] == [("seekh kabab", 3)]
    assert s.plan_order([PlanLine("seekh kabab", 1)]).ok  # a lower plan quantity still lowers the cart
    assert [(i.name, i.quantity) for i in s.items] == [("seekh kabab", 1)]


def test_price_lock_conflict_refused(make_brief):
    s = _no_charges(_menu_session(make_brief))
    s.hear("Sorry, seekh kabab is seven fifty now")
    assert s.plan_order([PlanLine("seekh kabab", 2, Decimal("800"))]).ok
    result = s.plan_order([PlanLine("seekh kabab", 2, Decimal("750"))])
    assert not result.ok
    assert "the restaurant already said seekh kabab is 800 PKR" in result.message
    assert "at 800 PKR each" in s.add_item("seekh kabab", 2).message


def test_duplicate_check_spans_substitutes(make_brief):
    s = _menu_session(make_brief)
    result = s.plan_order([PlanLine("naan", 2), PlanLine("raita", 1, substitutes=("Naans",))])
    assert not result.ok
    assert "'Naans' is in the plan twice (as an item or a substitute)" in result.message


def test_fixed_list_session_does_not_feed_heard_menu(brief, make_brief, monkeypatch):
    from order_agent.model.planning import HeardMenu

    def fail(self, text):
        raise AssertionError("HeardMenu fed")

    monkeypatch.setattr(HeardMenu, "restaurant_said", fail)
    monkeypatch.setattr(HeardMenu, "agent_said", fail)
    s = OrderSession(brief, NOW, listen=True)
    s.agent_said("Do you have chicken biryani?")
    s.hear("Yes, nine hundred")
    menu = OrderSession(make_brief(wanted=[], goal="BBQ dinner"), NOW, listen=True)
    try:
        menu.hear("We have naan")
    except AssertionError:
        pass
    else:
        raise AssertionError("a menu-mode session must feed its HeardMenu")


# --- final review #3: in menu mode a deliver-by earlier than the call's clock time is the next day

def test_menu_deadline_after_midnight_is_next_day(make_brief):
    from datetime import time

    brief = make_brief(wanted=[], goal="BBQ dinner for two", call_time=datetime(2026, 12, 9, 23, 0), deliver_by=time(0, 30))
    s = OrderSession(brief, NOW, listen=False)
    s.agent_said("What do you have in BBQ, and the prices?")
    s.hear(MENU)
    assert s.plan_order([PlanLine("chicken tikka boti", 2, Decimal("900"))]).ok
    assert s.add_item("chicken tikka boti", 2).ok
    assert s.set_fees(Decimal("150"), Decimal("0")).ok
    result = s.confirm_order(Decimal("1950"), 45)
    assert result.ok, result.message
    assert s.delivery_eta == datetime(2026, 12, 9, 23, 45)


def test_fixed_mode_deadline_is_the_call_date(make_brief):
    from datetime import time

    s = OrderSession(make_brief(call_time=datetime(2026, 12, 9, 23, 0), deliver_by=time(0, 30)), NOW)
    assert s.add_item("chicken biryani", 2, Decimal("900")).ok
    assert s.set_fees(Decimal("150"), Decimal("0")).ok
    result = s.confirm_order(Decimal("1950"), 45)
    assert not result.ok and "after the 00:30 deadline" in result.message


# --- final review #4: in menu mode an avoid word also hits inside dish words ("nut" in "walnut")

CRUMBLE = ("We have chocolate chip cookie 280, peanut butter cookie 300, double chocolate cookie 320, "
           "walnut brownie 400 and fudge brownie 350")


def _crumble_session(make_brief, never) -> OrderSession:
    s = OrderSession(make_brief(wanted=[], goal="cookies and brownies", never=never), NOW, listen=True)
    s.agent_said("What do you have, and the prices?")
    s.hear(CRUMBLE)
    return _no_charges(s)


def test_menu_avoid_stem_inside_dish_words(make_brief):
    s = _crumble_session(make_brief, ["nuts"])
    for dish in ("walnut brownie", "peanut butter cookie"):
        result = s.plan_order([PlanLine(dish, 1)])
        assert not result.ok and "'nuts'" in result.message, dish
    assert s.plan_order([PlanLine("chocolate chip cookie", 2, Decimal("280")), PlanLine("fudge brownie", 1, Decimal("350"))]).ok


def test_menu_avoid_whole_word_still_hits(make_brief):
    s = _crumble_session(make_brief, ["chocolate"])
    result = s.plan_order([PlanLine("double chocolate cookie", 1)])
    assert not result.ok and "'chocolate'" in result.message
    assert s.plan_order([PlanLine("fudge brownie", 2, Decimal("350"))]).ok


def test_fixed_mode_avoid_is_whole_words_only(make_brief):
    brief = make_brief(wanted=[WantedLine(item="walnut brownie", quantity=1)], never=["nuts"])
    assert OrderSession(brief, NOW).add_item("walnut brownie", 1, Decimal("400")).ok


SAME_REFUSAL = ("You got this same refusal before. Ask the restaurant to confirm the exact dish name, then plan with the "
                "name they say.")


def test_same_refusal_twice_in_a_row_says_to_confirm_the_name(make_brief):
    s = _menu_session(make_brief)
    first = s.plan_order([PlanLine("chicken tikka", 1)])
    assert not first.ok and SAME_REFUSAL not in first.message
    second = s.plan_order([PlanLine("chicken tikka", 1)])
    assert not second.ok and second.message == first.message + " " + SAME_REFUSAL
    other = s.plan_order([PlanLine("mutton karahi", 1)])
    assert not other.ok and SAME_REFUSAL not in other.message


def test_same_refusal_note_not_in_fixed_mode(brief):
    s = OrderSession(brief, NOW)
    first = s.plan_order([PlanLine("naan", 1)])
    assert s.plan_order([PlanLine("naan", 1)]).message == first.message
