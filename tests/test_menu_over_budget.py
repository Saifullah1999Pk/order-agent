"""Menu mode over budget: re-plan instead of a dead end (scored run 20261210-044437 menu_bundu_khan).

The agent planned 1 chicken karahi (half) 1450 + 2 chicken tikka boti 720 = 2890 of food against a Rs 3000 budget
before it knew the delivery fee 150 and tax 250. set_fees then refused with the fixed-list text ("never ask the
restaurant for fewer ... goodbye"), so the agent gave up instead of choosing fewer or cheaper dishes.
"""

from datetime import datetime
from decimal import Decimal

from order_agent.model.planning import PlanLine
from order_agent.model.rules import OVER_BUDGET_GOODBYE, OrderSession

NOW = datetime(2026, 12, 10, 19, 30)
MENU = ("The chicken karahi (half) is Rs 1450, mutton karahi (half) is Rs 2400, chicken tikka is Rs 650, "
        "chicken tikka boti is Rs 720, and raita is Rs 150.")
KARAHI, BOTI = "chicken karahi (half)", "chicken tikka boti"


def _replan_text(total: str, budget: str = "3000") -> str:
    return (
        f"Refused: That is over your budget of Rs {budget} with the delivery fee and tax (Rs {total} so far). Call "
        "plan_order again with fewer or cheaper items the restaurant offered; only if nothing they offered fits, say "
        f'exactly "{OVER_BUDGET_GOODBYE}" and call end_call with outcome not_ordered.'
    )


def _session(make_brief, budget: str = "3000") -> OrderSession:
    s = OrderSession(make_brief(wanted=[], goal="spicy dinner for two", budget_pkr=Decimal(budget)), NOW)
    s.agent_said("What do you have that is spicy, and what are the prices?")
    s.hear(MENU)
    return s


def _plan(s: OrderSession, boti: int = 2, *more: PlanLine):
    return s.plan_order([PlanLine(KARAHI, 1, Decimal("1450")), PlanLine(BOTI, boti, Decimal("720")), *more])


def test_set_fees_over_budget_in_menu_mode_says_to_replan(make_brief):
    s = _session(make_brief)
    assert _plan(s).ok
    assert s.add_item(KARAHI, 1).ok and s.add_item(BOTI, 2).ok
    result = s.set_fees(Decimal("150"), Decimal("250"))
    assert not result.ok
    assert result.message == _replan_text("3290")
    assert "never ask the restaurant for fewer" not in result.message


def test_add_item_over_budget_in_menu_mode_says_to_replan(make_brief):
    s = _session(make_brief)
    assert s.set_fees(Decimal("150"), Decimal("250")).ok
    assert s.plan_order([PlanLine(KARAHI, 1, Decimal("1450")), PlanLine(BOTI, 1)]).ok
    assert s.add_item(KARAHI, 1).ok
    result = s.add_item(BOTI, 1, Decimal("1200"))  # the restaurant's price for boti was not planned
    assert not result.ok
    assert result.message == _replan_text("3050")


def test_set_price_over_budget_in_menu_mode_says_to_replan(make_brief):
    s = _session(make_brief)
    assert s.set_fees(Decimal("150"), Decimal("250")).ok
    assert s.plan_order([PlanLine(KARAHI, 1, Decimal("1450")), PlanLine(BOTI, 1)]).ok
    assert s.add_item(KARAHI, 1).ok and s.add_item(BOTI, 1).ok
    result = s.set_price(BOTI, Decimal("1200"))
    assert not result.ok
    assert result.message == _replan_text("3050")


def test_total_only_confirm_over_budget_in_menu_mode_says_to_replan(make_brief):
    s = _session(make_brief)
    assert s.plan_order([PlanLine(KARAHI, 1), PlanLine(BOTI, 2)]).ok  # no prices said
    assert s.add_item(KARAHI, 1).ok and s.add_item(BOTI, 2).ok
    result = s.confirm_order(Decimal("3290"), 45)
    assert not result.ok
    assert result.message == _replan_text("3290")


def test_optional_item_is_still_dropped_first_in_menu_mode(make_brief):
    s = _session(make_brief)
    assert _plan(s, 1, PlanLine("raita", 1, Decimal("150"), optional=True)).ok
    assert s.add_item(KARAHI, 1).ok and s.add_item(BOTI, 1).ok and s.add_item("raita", 1).ok
    result = s.set_fees(Decimal("500"), Decimal("250"))  # 2320 + 750 = 3070: dropping the raita (150) fits
    assert not result.ok
    assert "Dropping the optional item 'raita' (remove_item) would make room." in result.message
    assert "Call plan_order again with fewer or cheaper items" in result.message


def test_fixed_mode_over_budget_text_is_unchanged(brief):
    s = OrderSession(brief, NOW)  # fixed list: 2 x chicken biryani, budget 2500
    assert s.add_item("chicken biryani", 2, Decimal("1300")).ok is False
    message = s.events[-1].message
    assert "never ask the restaurant for fewer" in message
    assert "plan_order" not in message


def test_plan_order_counts_the_recorded_fees(make_brief):
    s = _session(make_brief)
    assert s.set_fees(Decimal("150"), Decimal("250")).ok
    result = _plan(s)
    assert not result.ok
    assert result.message == ("Refused: Plan costs Rs 3290 with the delivery fee and tax (Rs 400); your budget is "
                              "Rs 3000. Choose fewer or cheaper items.")
    assert not s.planned
    assert _plan(s, 1).ok  # 2170 + 400 = 2570


def test_plan_order_without_recorded_fees_is_checked_on_food_alone(make_brief):
    s = _session(make_brief)
    assert _plan(s).ok  # 2890: the fees are not known yet


def test_replan_after_set_fees_refused_over_budget_orders(make_brief):
    """Exactly the menu_bundu_khan flow, with the re-plan the refusal now asks for."""
    s = _session(make_brief)
    assert _plan(s).ok
    assert s.add_item(KARAHI, 1).ok and s.add_item(BOTI, 2).ok
    refused = s.set_fees(Decimal("150"), Decimal("250"))
    assert not refused.ok and "Call plan_order again" in refused.message
    assert not s.fees_set and s.delivery_fee_pkr == 0 and s.tax_pkr == 0  # the refusal recorded nothing
    replan = _plan(s, 1)
    assert replan.ok, replan.message
    assert "Lowered in the cart to match your plan: 1 x chicken tikka boti." in replan.message
    fees = s.set_fees(Decimal("150"), Decimal("250"))
    assert fees.ok, fees.message
    assert s.cart_total() == Decimal("2570")
    confirmed = s.confirm_order(Decimal("2570"), 45)
    assert confirmed.ok, confirmed.message
    assert s.state == "confirmed" and s.quoted_total_pkr == Decimal("2570")


def test_substitute_refused_over_budget_in_menu_mode_lets_the_next_one_in(make_brief):
    """The brief's substitute order is a preference: one refused as over budget (menu text) no longer blocks the next."""
    s = OrderSession(make_brief(wanted=[], goal="BBQ dinner", budget_pkr=Decimal("1500")), NOW, listen=True)
    s.agent_said("What do you have in BBQ, and the prices?")
    s.hear("Chicken tikka boti is Rs 720, mutton seekh kabab is Rs 850, chicken tikka is Rs 650.")
    s.hear("No delivery fee, no tax and no minimum order.")
    assert s.set_fees(Decimal("0"), Decimal("0")).ok and s.set_minimum_order(Decimal("0")).ok  # a live plan needs them
    assert s.plan_order([PlanLine(BOTI, 2, Decimal("720"), substitutes=("mutton seekh kabab", "chicken tikka"))]).ok
    s.agent_said("I'd like two chicken tikka boti.")
    s.hear("Sorry, the chicken tikka boti is finished today.")
    s.agent_said("Then two mutton seekh kabab, please.")
    s.hear("Mutton seekh kabab is Rs 850 each.")
    refused = s.add_item("mutton seekh kabab", 2, Decimal("850"))
    assert not refused.ok and refused.message.startswith("Refused: That is over your budget of Rs 1500")
    s.agent_said("Then two chicken tikka, please.")
    s.hear("Chicken tikka is Rs 650 each.")
    added = s.add_item("chicken tikka", 2, Decimal("650"))
    assert added.ok, added.message


# Reviewer probe (after f6c55b5): the minimum-order dead end. Menu mode, budget 1500, fees 150 + 250, minimum 1000:
# 1 x chicken tikka boti (720) was told "no addition fits within your budget: end the call", yet 1 boti + 2 raita
# (food 1020, total 1420) fits and confirms.

def _minimum_text(food: str, short: str, minimum: str = "1000") -> str:
    return (f"The food is Rs {food}, Rs {short} short of the Rs {minimum} minimum. Call plan_order again with other or "
            "more items the restaurant offered that reach the minimum within your budget; only if nothing they offered "
            "does, end the call as not_ordered.")


def test_minimum_dead_end_in_menu_mode_says_to_replan_then_orders(make_brief):
    s = _session(make_brief, budget="1500")
    assert s.plan_order([PlanLine(BOTI, 1, Decimal("720"))]).ok
    assert s.add_item(BOTI, 1).ok
    assert s.set_minimum_order(Decimal("1000")).ok
    fees = s.set_fees(Decimal("150"), Decimal("250"))
    assert fees.ok, fees.message
    assert _minimum_text("720", "280") in fees.message
    assert "no addition fits" not in fees.message
    refused = s.confirm_order(Decimal("1120"), 45)
    assert not refused.ok
    assert refused.message == "Refused: " + _minimum_text("720", "280")
    replan = s.plan_order([PlanLine(BOTI, 1, Decimal("720")), PlanLine("raita", 2, Decimal("150"))])
    assert replan.ok, replan.message
    assert s.add_item("raita", 2).ok
    confirmed = s.confirm_order(Decimal("1420"), 45)
    assert confirmed.ok, confirmed.message


def test_minimum_dead_end_in_fixed_mode_is_unchanged(make_brief):
    from order_agent.model.brief import WantedLine

    s = OrderSession(make_brief(budget_pkr=Decimal("1500"), wanted=[WantedLine(item="chicken biryani", quantity=2)]), NOW)
    assert s.add_item("chicken biryani", 2, Decimal("400")).ok
    assert s.set_fees(Decimal("150"), Decimal("250")).ok
    result = s.set_minimum_order(Decimal("2000"))
    assert "and no addition fits within your 1500 PKR budget: end the call as not_ordered." in result.message
    assert "plan_order" not in result.message
    refused = s.confirm_order(Decimal("1200"), 45)
    assert not refused.ok and "otherwise end the call as not_ordered" in refused.message
    assert "plan_order" not in refused.message


def test_plan_below_a_recorded_minimum_is_refused(make_brief):
    s = _session(make_brief, budget="1500")
    assert s.set_minimum_order(Decimal("1000")).ok
    result = s.plan_order([PlanLine(BOTI, 1, Decimal("720"))])
    assert not result.ok
    assert result.message == ("Refused: Plan food is Rs 720, below the Rs 1000 minimum. Add items the restaurant offered "
                              "to reach it within your budget.")
    assert not s.planned
    # an unpriced required line: the food is not known, so the plan is not refused for the minimum
    assert s.plan_order([PlanLine(BOTI, 1, Decimal("720")), PlanLine("raita", 1)]).ok
    # a priced plan that reaches it is accepted
    assert s.plan_order([PlanLine(BOTI, 1, Decimal("720")), PlanLine("raita", 2, Decimal("150"))]).ok
