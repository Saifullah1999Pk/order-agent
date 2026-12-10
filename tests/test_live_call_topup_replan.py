"""Saif's live call 20261210-141442 (Bundu Khan, budget 3000, delivery 150 + tax 250, minimum 1000).

Plan 1 chicken tikka + 1 chicken karahi; both added; the karahi was finished, so it was removed; re-plan 1 chicken
tikka + 2 malai boti (food 2230, total 2630). The agent then added chicken tikka x1 AGAIN although 1 was already in
the cart, and it was accepted as a minimum-order top-up (food 650 < 1000) while the 2 malai boti of the plan were not
in the cart yet. The malai boti add then went over budget (3280), the agent re-planned 2 tikka + 1 malai, and the
restaurant heard the order change twice.

R1: add_item may not go past a line's planned quantity for a minimum top-up while another required line is missing
or short. R2: the menu plan-accepted message says what is already in the cart and what to add.
"""

from datetime import datetime
from decimal import Decimal

from order_agent.model.brief import WantedLine
from order_agent.model.planning import PlanLine
from order_agent.model.rules import OrderSession

NOW = datetime(2026, 12, 10, 14, 14, 52)
TIKKA, MALAI, KARAHI = "chicken tikka", "malai boti", "chicken karahi"


def _call(make_brief) -> OrderSession:
    """The call up to the first plan: menu, prices, fees and minimum heard and recorded."""
    s = OrderSession(make_brief(wanted=[], goal="something spicy for dinner", budget_pkr=Decimal("3000")), NOW, listen=True)
    s.agent_said("Hello, I would like to place a delivery order.")
    s.hear("Hello.")
    s.hear("What would you like?")
    s.agent_said("What do you have that is spicy, and what are the prices? Also, is there a delivery fee, tax, or minimum order?")
    s.hear("Yes, so for spicy foods we have chicken tikka, malai boti and chicken karahi.")
    s.agent_said("Could you tell me the prices of chicken tikka, malai boti, and chicken karahi, and also the delivery fee, "
                 "tax, and minimum order?")
    s.hear("chicken tikka is for 650 rupees, malai boti is for 790 and chicken karahi")
    s.hear("Thanks for 1,450 rupees.")
    s.agent_said("Could you please tell me the delivery fee, tax, and minimum order?")
    s.hear("The delivery fee is...   150 Rupees   The tax is 250 rupees.")
    assert s.set_fees(Decimal("150"), Decimal("250")).ok
    s.hear("And the minimum order is 1000 rupees.")
    assert s.set_minimum_order(Decimal("1000")).ok
    return s


def test_first_plan_lists_everything_to_add(make_brief):
    s = _call(make_brief)
    plan = s.plan_order([PlanLine(TIKKA, 1, Decimal("650")), PlanLine(KARAHI, 1, Decimal("1450"))])
    assert plan.ok, plan.message
    assert plan.message == ("Plan accepted. Your order is now: 1 x chicken tikka, 1 x chicken karahi. "
                            "Add with add_item: 1 x chicken tikka, 1 x chicken karahi. "
                            "Say your whole order to the restaurant once.")


def test_replan_says_what_is_in_the_cart_and_what_to_add(make_brief):
    s = _call(make_brief)
    assert s.plan_order([PlanLine(TIKKA, 1, Decimal("650")), PlanLine(KARAHI, 1, Decimal("1450"))]).ok
    s.agent_said("I would like to order one chicken tikka and one chicken karahi.")
    s.hear("Sure we can do that.")
    assert s.add_item(TIKKA, 1, Decimal("650")).ok
    assert s.add_item(KARAHI, 1, Decimal("1450")).ok
    s.hear("Hello.")
    s.hear("The karahi is finished today.")
    assert s.remove_item(KARAHI).ok
    replan = s.plan_order([PlanLine(TIKKA, 1, Decimal("650")), PlanLine(MALAI, 2, Decimal("790"))])
    assert replan.ok, replan.message
    assert replan.message == ("Plan accepted. Your order is now: 1 x chicken tikka, 2 x malai boti. "
                              "Already in your cart: 1 x chicken tikka. Add with add_item: 2 x malai boti. "
                              "Say your whole order to the restaurant once.")

    # R1: the call's next step, tikka x1 again, is refused while the malai boti is missing
    again = s.add_item(TIKKA, 1, Decimal("650"))
    assert not again.ok
    assert again.message == ("Refused: your order already has 1 x chicken tikka; add the other items of your order "
                             "first (2 x malai boti).")
    assert [(i.name, i.quantity) for i in s.items] == [(TIKKA, 1)]

    malai = s.add_item(MALAI, 2, Decimal("790"))
    assert malai.ok, malai.message
    assert s.cart_total() == Decimal("2630")
    s.agent_said("Could I please also have two malai boti?")
    s.hear("2,630 rupees.")
    s.hear("The delivery time will be 45 minutes.")
    s.agent_said("The address is House 12, Street 4, F-7/2, Islamabad, and my number is 0300-0000000.")
    confirmed = s.confirm_order(Decimal("2630"), 45, [(TIKKA, 1), (MALAI, 2)])
    assert confirmed.ok, confirmed.message


def test_replan_lists_a_cart_already_full_and_dropped_items(make_brief):
    s = _call(make_brief)
    assert s.plan_order([PlanLine(TIKKA, 1, Decimal("650")), PlanLine(KARAHI, 1, Decimal("1450"))]).ok
    assert s.add_item(TIKKA, 1, Decimal("650")).ok
    assert s.add_item(KARAHI, 1, Decimal("1450")).ok
    replan = s.plan_order([PlanLine(MALAI, 2, Decimal("790")), PlanLine(TIKKA, 1, Decimal("650"), optional=True)])
    assert replan.ok, replan.message
    assert replan.message.startswith(
        "Plan accepted. Your order is now: 2 x malai boti (optional: 1 x chicken tikka). "
        "Already in your cart: 1 x chicken tikka. Add with add_item: 2 x malai boti. "
        "Say your whole order to the restaurant once.")
    assert "Removed from the cart, as no longer in your plan: chicken karahi." in replan.message


def test_partly_filled_line_may_add_up_to_the_plan_only(make_brief):
    s = _call(make_brief)
    assert s.plan_order([PlanLine(TIKKA, 2, Decimal("650")), PlanLine(MALAI, 1, Decimal("790"))]).ok
    refused = s.add_item(TIKKA, 3, Decimal("650"))
    assert not refused.ok
    assert refused.message == ("Refused: your order has 2 x chicken tikka and 0 are in the cart; add at most 2 now, "
                               "and add the other items of your order first (1 x malai boti).")
    assert s.add_item(TIKKA, 2, Decimal("650")).ok


def test_fixed_brief_topup_waits_for_the_other_required_lines(make_brief):
    """Fixed mode too (the replay of saved calls shows no decision change)."""
    s = OrderSession(make_brief(wanted=[WantedLine(item="chicken biryani", quantity=1), WantedLine(item="naan", quantity=2)]),
                     datetime(2026, 11, 23, 19, 30))
    assert s.set_minimum_order(Decimal("2000")).ok
    assert s.add_item("chicken biryani", 1, Decimal("900")).ok
    refused = s.add_item("chicken biryani", 1, Decimal("900"))
    assert not refused.ok
    assert refused.message == ("Refused: your order already has 1 x chicken biryani; add the other items of your order "
                               "first (2 x naan).")
    assert s.add_item("naan", 2, Decimal("50")).ok
    assert s.add_item("chicken biryani", 1, Decimal("900")).ok  # food 1000 < 2000: the top-up is allowed now


def test_fixed_brief_optional_lines_do_not_block_a_topup(make_brief):
    s = OrderSession(make_brief(budget_pkr=Decimal("4000")), datetime(2026, 11, 23, 19, 30))  # 2 x biryani, raita optional
    assert s.set_minimum_order(Decimal("2000")).ok
    assert s.add_item("chicken biryani", 2, Decimal("900")).ok
    assert s.add_item("chicken biryani", 1, Decimal("900")).ok  # only the optional raita is missing
