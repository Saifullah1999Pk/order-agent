"""Menu mode: prices and fees before the plan (Saif's live calls 2026-12-10).

In reports 20261210-120651 (Crumble), 20261210-120956 (Bundu Khan, karahi finished) and 20261210-121424 (avoid
chicken, budget 1500) the agent called plan_order with no unit prices, said its order aloud straight away and asked
the prices only afterwards. The plan's budget check (priced required lines + recorded fees) then had nothing to check,
so the budget problems came up after the order was said: an optional item dropped after it was said, and a corrected
price over budget that made the agent give up instead of re-planning.

Now, in a live (listening) menu-mode session, plan_order needs a heard price on every line and the delivery fee, tax
and minimum order known first, so its budget check covers the whole all-in total before the order is said.
"""

from datetime import datetime
from decimal import Decimal

from order_agent.model.planning import PlanLine
from order_agent.model.rules import OVER_BUDGET_GOODBYE, OrderSession

NOW = datetime(2026, 12, 10, 12, 14)
MUTTON, BEEF, NAAN = "mutton seekh kabab", "beef seekh kabab", "naan"
NO_CHICKEN = {"chicken": ["chicken"]}  # call 4 (20261210-121424): edited goal: avoid chicken (the default brief's beef rule is off)

PRICES_FIRST = ("Refused: ask the restaurant the price of {names} first, then call plan_order with the prices they "
                "said. Do not say your order yet.")
CHARGES_FIRST = "Refused: ask about the {what} first (one question), record {them}, then plan. Do not say your order yet."
# a live plan's way out: first one question for other options (changed after live call 20261214-073952, where the agent
# gave up without asking), then the exact goodbye code ends the call on (fix round 1)
ASK_OPTIONS = "Do you have anything without chicken, or anything cheaper?"
LIVE_EXIT = f' only if nothing they offered fits your budget, ask the restaurant once, exactly: "{ASK_OPTIONS}" and wait for their answer.'
GOODBYE_EXIT = f' only if nothing they offered fits your budget, say exactly "{OVER_BUDGET_GOODBYE}" and call end_call with outcome not_ordered.'
REPLAN_BEFORE_GIVING_UP = ("Refused: call plan_order again with cheaper items the restaurant offered before giving up; "
                           "if nothing fits, end the call.")


def _session(make_brief, budget: str = "1500") -> OrderSession:
    s = OrderSession(make_brief(wanted=[], goal="spicy dinner, no chicken", budget_pkr=Decimal(budget), never=NO_CHICKEN),
                     NOW, listen=True)
    s.agent_said("What do you have that is spicy for dinner, and what are the prices? And is there a delivery fee, tax, "
                 "or minimum order?")
    s.hear("We have mutton seekh kabab and beef seekh kabab.")
    s.hear("And naan.")
    return s


def _prices(s: OrderSession) -> None:
    s.agent_said("How much is one mutton seekh kabab, one beef seekh kabab and one naan?")
    s.hear("The mutton seekh kabab is for 850, the beef seekh kabab is for 780 and naan is 60 rupees.")


def _charges(s: OrderSession, minimum: str = "1000") -> None:
    s.hear(f"Delivery fee is 150 rupees, no tax, and the minimum order is {minimum}.")
    assert s.set_fees(Decimal("150"), Decimal("0")).ok
    assert s.set_minimum_order(Decimal(minimum)).ok


# --- rule 1: every line priced, as the restaurant said it

def test_plan_needs_prices_for_every_line(make_brief):
    s = _session(make_brief)
    _charges(s)
    # no prices at all, an optional line too
    result = s.plan_order([PlanLine(MUTTON, 1), PlanLine(NAAN, 3), PlanLine(BEEF, 1, optional=True)])
    assert not result.ok
    assert result.message == PRICES_FIRST.format(names=f"{MUTTON}, {NAAN} and {BEEF}")
    assert not s.planned
    _prices(s)
    # partly priced: only the unpriced lines are named (an optional one included)
    result = s.plan_order([PlanLine(MUTTON, 1, Decimal("850")), PlanLine(NAAN, 3), PlanLine(BEEF, 1, optional=True)])
    assert not result.ok
    assert result.message == PRICES_FIRST.format(names=f"{NAAN} and {BEEF}")
    # a price the restaurant did not say is still refused by the heard-price check
    result = s.plan_order([PlanLine(MUTTON, 1, Decimal("800")), PlanLine(NAAN, 3, Decimal("60"))])
    assert not result.ok and "has not said 800" in result.message
    # substitutes need no price
    result = s.plan_order([PlanLine(MUTTON, 1, Decimal("850"), substitutes=(BEEF,)), PlanLine(NAAN, 3, Decimal("60"))])
    assert result.ok, result.message
    assert [e.ok for e in s.events if e.tool == "plan_order"] == [False, False, False, True]


def test_bare_session_may_still_plan_unpriced(make_brief):
    """A session without listening (unit tests of the cart rules) is not held to the live-call rules, like spec 004/005."""
    s = OrderSession(make_brief(wanted=[], goal="spicy dinner", budget_pkr=Decimal("1500"), never=NO_CHICKEN), NOW)
    s.agent_said("What do you have?")
    s.hear("We have mutton seekh kabab and naan.")
    assert s.plan_order([PlanLine(MUTTON, 1), PlanLine(NAAN, 2)]).ok


# --- rule 2: delivery fee, tax and minimum order known first

def test_plan_needs_fees_and_minimum_first(make_brief):
    s = _session(make_brief)
    _prices(s)
    plan = [PlanLine(MUTTON, 1, Decimal("850")), PlanLine(NAAN, 3, Decimal("60"))]
    result = s.plan_order(plan)
    assert not result.ok
    assert result.message == CHARGES_FIRST.format(what="delivery fee, tax and minimum order", them="them")
    s.hear("Delivery fee is 150 rupees.")
    assert s.set_fees(Decimal("150"), None).ok
    result = s.plan_order(plan)
    assert result.message == CHARGES_FIRST.format(what="tax and minimum order", them="them")
    s.hear("No tax.")
    assert s.set_fees(None, Decimal("0")).ok
    result = s.plan_order(plan)
    assert result.message == CHARGES_FIRST.format(what="minimum order", them="it")
    s.hear("And no minimum order.")
    assert s.set_minimum_order(Decimal("0")).ok
    result = s.plan_order(plan)
    assert result.ok, result.message


def test_plan_names_missing_prices_and_charges_together(make_brief):
    s = _session(make_brief)
    result = s.plan_order([PlanLine(MUTTON, 2), PlanLine(BEEF, 2)])  # exactly call 4's first plan
    assert not result.ok
    assert result.message == (f"Refused: ask the restaurant the price of {MUTTON} and {BEEF}, and about the delivery fee, "
                              "tax and minimum order (one question), record them, then call plan_order with the prices "
                              "they said. Do not say your order yet.")


def test_plan_charges_asked_twice_unanswered_count_as_known(make_brief):
    """As confirm_order: asked in two restaurant turns and still not answered, the plan is not blocked forever."""
    s = _session(make_brief)
    _prices(s)
    s.hear("Delivery fee is 150 rupees, no tax.")
    assert s.set_fees(Decimal("150"), Decimal("0")).ok
    s.agent_said("Is there a minimum order?")
    s.hear("Okay.")
    s.agent_said("Sorry, is there a minimum order?")
    s.hear("What would you like?")
    assert s.plan_order([PlanLine(MUTTON, 1, Decimal("850")), PlanLine(NAAN, 3, Decimal("60"))]).ok


# --- rule 3: the budget check covers the full all-in total, optional lines included

def test_plan_refuses_optional_that_breaks_budget(make_brief):
    s = _session(make_brief)
    _prices(s)
    s.hear("Delivery fee is 150 rupees, no tax, and there is no minimum order.")
    assert s.set_fees(Decimal("150"), Decimal("0")).ok
    assert s.set_minimum_order(Decimal("0")).ok
    # required 850 + 150 = 1000 fits; with the optional beef (780) it is 1780, over 1500
    result = s.plan_order([PlanLine(MUTTON, 1, Decimal("850")), PlanLine(BEEF, 1, Decimal("780"), optional=True)])
    assert not result.ok
    assert result.message == (f"Refused: Plan costs Rs 1780 with the optional {BEEF} and the delivery fee and tax "
                              f"(Rs 150); your budget is Rs 1500. Drop {BEEF} or choose cheaper items.")
    assert not s.planned
    # the required lines alone over budget: the all-in refusal, as before
    result = s.plan_order([PlanLine(MUTTON, 2, Decimal("850"))])
    assert result.message == ("Refused: Plan costs Rs 1850 with the delivery fee and tax (Rs 150); your budget is "
                              "Rs 1500. A plan can still change: lower a quantity first, then swap or drop an item;" + LIVE_EXIT)
    # an optional line that fits is accepted
    assert s.plan_order([PlanLine(MUTTON, 1, Decimal("850")), PlanLine(NAAN, 2, Decimal("60"), optional=True)]).ok


def test_plan_with_no_fees_still_says_all_in(make_brief):
    """With the fees known to be none the budget check is still the all-in total (not 'before fees')."""
    s = _session(make_brief)
    _prices(s)
    s.hear("No delivery fee, no tax, no minimum order.")
    assert s.set_fees(Decimal("0"), Decimal("0")).ok
    assert s.set_minimum_order(Decimal("0")).ok
    result = s.plan_order([PlanLine(MUTTON, 2, Decimal("850"))])
    assert result.message == ("Refused: Plan costs Rs 1700 with the delivery fee and tax (Rs 0); your budget is Rs 1500. "
                              "A plan can still change: lower a quantity first, then swap or drop an item;" + LIVE_EXIT)


# --- rule 5: over budget after a plan, giving up is refused once without a re-plan

def _planned_then_corrected_over_budget(make_brief) -> OrderSession:
    """Call 4's path: a price misheard low (250), planned, then corrected upward (850) over the budget."""
    s = _session(make_brief)
    s.agent_said("How much is one mutton seekh kabab and one naan?")
    s.hear("The mutton seekh kabab is for 250 and naan is 60.")
    s.hear("Delivery fee is 150 rupees, no tax, and there is no minimum order.")
    assert s.set_fees(Decimal("150"), Decimal("0")).ok
    assert s.set_minimum_order(Decimal("0")).ok
    assert s.plan_order([PlanLine(MUTTON, 2, Decimal("250")), PlanLine(NAAN, 2, Decimal("60"))]).ok
    s.agent_said("I'd like two mutton seekh kabab and two naan, please.")
    assert s.add_item(MUTTON, 2).ok and s.add_item(NAAN, 2).ok
    s.hear("Sorry, the mutton seekh kabab is for 850.")
    refused = s.set_price(MUTTON, Decimal("850"), price_corrected=True)
    assert not refused.ok and refused.message.startswith("Refused: That is over your budget of Rs 1500")
    assert "Call plan_order again" in refused.message  # the tool text already says to re-plan
    return s


def test_menu_end_call_over_budget_refused_once_without_replan(make_brief):
    s = _planned_then_corrected_over_budget(make_brief)
    result = s.end("not_ordered", "over budget")
    assert not result.ok
    assert result.message == REPLAN_BEFORE_GIVING_UP
    assert s.state == "open"
    # once per call; then it must have asked for other options (live call 20261214-073952)
    s.agent_said(ASK_OPTIONS)
    s.hear("No, sorry.")
    assert s.end("not_ordered", "over budget").ok
    assert s.state == "ended"


def test_menu_end_call_after_a_replan_is_not_refused(make_brief):
    s = _planned_then_corrected_over_budget(make_brief)
    replan = s.plan_order([PlanLine(MUTTON, 2, Decimal("850"))])  # tried, still too dear
    assert not replan.ok
    s.agent_said(ASK_OPTIONS)  # live call 20261214-073952: asked before giving up
    s.hear("No, sorry.")
    assert s.end("not_ordered", "nothing they offered fits").ok


def test_menu_end_call_without_over_budget_is_not_refused(make_brief):
    s = _session(make_brief)
    assert s.end("not_ordered", "nothing fitted the goal").ok


def test_fixed_mode_end_call_over_budget_is_not_refused(brief):
    s = OrderSession(brief, NOW)
    assert not s.add_item("chicken biryani", 2, Decimal("1300")).ok  # over the 2500 budget
    assert s.end("not_ordered", "over budget").ok


# --- end to end: call 4 (20261210-121424) as it should have gone

def test_corrected_call_four_plans_with_prices_and_fees_then_orders(make_brief):
    s = _session(make_brief)
    _prices(s)
    _charges(s)  # delivery 150, no tax, minimum 1000
    two_and_two = s.plan_order([PlanLine(MUTTON, 2, Decimal("850")), PlanLine(BEEF, 2, Decimal("780"))])
    assert not two_and_two.ok
    assert two_and_two.message == ("Refused: Plan costs Rs 3410 with the delivery fee and tax (Rs 150); your budget is "
                                   "Rs 1500. A plan can still change: lower a quantity first, then swap or drop an item;" + LIVE_EXIT)
    below_minimum = s.plan_order([PlanLine(MUTTON, 1, Decimal("850")), PlanLine(NAAN, 2, Decimal("60"))])
    assert not below_minimum.ok
    assert below_minimum.message == ("Refused: Plan food is Rs 970, below the Rs 1000 minimum. Add items the restaurant "
                                     "offered to reach it within your budget;" + LIVE_EXIT)
    plan = s.plan_order([PlanLine(MUTTON, 1, Decimal("850")), PlanLine(NAAN, 3, Decimal("60"))])
    assert plan.ok, plan.message
    assert not s.items  # nothing in the cart before the order is said
    s.agent_said("I'd like one mutton seekh kabab and three naan for delivery, please.")
    assert s.add_item(MUTTON, 1).ok
    assert s.add_item(NAAN, 3).ok
    assert s.cart_total() == Decimal("1180")
    s.agent_said("My delivery address is House 12, Street 4, F-7/2, Islamabad, and my callback number is 0300-0000000.")
    s.hear("Your total is 1180 rupees, delivery in 40 minutes.")
    confirmed = s.confirm_order(Decimal("1180"), 40, [(MUTTON, 1), (NAAN, 3)])
    assert confirmed.ok, confirmed.message
    assert all(e.ok for e in s.events if e.tool != "plan_order")  # nothing went wrong after the plan


# --- the eval's menu_over_budget dead end: no plan can be accepted, so the plan refusals say how to end


def test_live_plan_refusals_name_the_way_out_when_nothing_fits(make_brief):
    """Budget 1200, fees 150 + 250, minimum 1000 of food: every plan is over budget or below the minimum. With prices
    and fees required before a plan, no cart tool's re-plan-or-goodbye text is ever reached, so the plan refusals
    themselves say when to give up (evals/scenarios/menu_over_budget.yaml)."""
    s = _session(make_brief, budget="1200")
    _prices(s)
    s.hear("Delivery fee is 150, tax is 250 and the minimum order is 1000.")
    assert s.set_fees(Decimal("150"), Decimal("250")).ok and s.set_minimum_order(Decimal("1000")).ok
    over = s.plan_order([PlanLine(MUTTON, 1, Decimal("850")), PlanLine(NAAN, 3, Decimal("60"))])  # 1030 + 400 = 1430
    assert over.message == ("Refused: Plan costs Rs 1430 with the delivery fee and tax (Rs 400); your budget is Rs 1200. "
                            "A plan can still change: lower a quantity first, then swap or drop an item;" + LIVE_EXIT)
    below = s.plan_order([PlanLine(MUTTON, 1, Decimal("850"))])  # 850 + 400 = 1250 is over budget too
    assert below.message.endswith("A plan can still change: lower a quantity first, then swap or drop an item;" + LIVE_EXIT)
    below = s.plan_order([PlanLine(NAAN, 3, Decimal("60"))])  # 180 + 400 fits, below the minimum
    assert below.message == ("Refused: Plan food is Rs 180, below the Rs 1000 minimum. Add items the restaurant offered "
                             "to reach it within your budget;" + LIVE_EXIT)
    s.agent_said(ASK_OPTIONS)
    s.hear("No, that is all.")
    assert s.plan_order([PlanLine(NAAN, 3, Decimal("60"))]).message.endswith(GOODBYE_EXIT)
    assert s.end("not_ordered", "nothing they offered fits the budget").ok  # no over-budget cart refusal: not held up


# --- fix round 1: a price that cannot be grounded must not stall the plan forever

NO_PRICES = "I'm sorry, I can't get clear prices, so I won't order today. Thank you, goodbye."


def _way_out(item: str) -> str:
    return (f" If they cannot give a clear price for one {item}, plan with other dishes they priced; if none fits, say "
            f'exactly "{NO_PRICES}" and end the call as not_ordered.')


def _no_charges(s: OrderSession) -> None:
    s.hear("No delivery fee, no tax and no minimum order.")
    assert s.set_fees(Decimal("0"), Decimal("0")).ok and s.set_minimum_order(Decimal("0")).ok


def test_total_only_restaurant_gets_a_way_out_after_two_asks(make_brief):
    s = _session(make_brief)
    _no_charges(s)
    s.agent_said("How much is one mutton seekh kabab?")
    s.hear("Two mutton seekh kabab will be 1700.")
    first = s.plan_order([PlanLine(MUTTON, 2)])
    assert first.message == PRICES_FIRST.format(names=MUTTON)  # asked once: no way out yet
    s.agent_said("Sorry, how much is one mutton seekh kabab?")
    s.hear("1700 for two.")
    second = s.plan_order([PlanLine(MUTTON, 2), PlanLine(NAAN, 2)])
    assert second.message == PRICES_FIRST.format(names=f"{MUTTON} and {NAAN}") + _way_out(MUTTON)  # naan never asked


def test_garbled_price_twice_gets_a_way_out_then_a_clear_price_plans(make_brief):
    s = _session(make_brief)
    _no_charges(s)
    s.agent_said("How much is one mutton seekh kabab?")
    s.hear("The mutton seekh kabab is 8 50.")  # Whisper: {8, 50}, not 850
    first = s.plan_order([PlanLine(MUTTON, 1, Decimal("850"))])
    assert first.message.startswith("Refused: the restaurant has not said 850.")
    assert "clear price" not in first.message  # one restaurant turn so far
    s.agent_said("Sorry, how much is one mutton seekh kabab?")
    s.hear("8 50.")
    second = s.plan_order([PlanLine(MUTTON, 1, Decimal("850"))])
    assert second.message.startswith("Refused: the restaurant has not said 850.")
    assert second.message.endswith(_way_out(MUTTON))
    s.hear("It is 850 rupees.")
    assert s.plan_order([PlanLine(MUTTON, 1, Decimal("850"))]).ok


def test_live_plan_price_texts_do_not_say_to_leave_the_price_out(make_brief):
    s = _session(make_brief)
    _prices(s)
    _no_charges(s)
    zero = s.plan_order([PlanLine(MUTTON, 1, Decimal("0"))])
    assert zero.message == (f"Refused: the price of '{MUTTON}' must be a number greater than zero. Ask the restaurant the "
                            f"price of one {MUTTON}, then plan with what they say.")
    assert s.plan_order([PlanLine(MUTTON, 1, Decimal("850"))]).ok
    s.hear("Sorry, mutton seekh kabab is 900 now.")
    locked = s.plan_order([PlanLine(MUTTON, 1, Decimal("900"))])
    assert locked.message == f"Refused: the restaurant already said {MUTTON} is 850 PKR. Plan it at that price."


def test_no_prices_goodbye_ends_the_call_in_code(make_brief, tmp_path):
    import asyncio
    import json

    from order_agent.jobs.restaurant_order.call import CallController
    from order_agent.jobs.restaurant_order.lines import SpokenTextGuard
    from order_agent.model.rules import NO_PRICES_GOODBYE

    assert NO_PRICES_GOODBYE == NO_PRICES
    calls = []
    guard = SpokenTextGuard(on_no_prices_goodbye=lambda: calls.append("no prices"), on_goodbye=lambda: calls.append("budget"))
    first, second = "I'm sorry, I can't get clear prices, so I won't order today.", "Thank you, goodbye."
    assert asyncio.run(guard(first, "sentence")) == first and calls == []
    assert asyncio.run(guard(second, "sentence")) == second and calls == ["no prices"]

    class Hooks:
        def __init__(self):
            self.log = []

        async def inject(self, text):
            self.log.append(("inject", text))

        async def hangup(self):
            self.log.append(("hangup",))

    async def run():
        c = CallController(make_brief(wanted=[], goal="spicy dinner", never=NO_CHICKEN), reports_dir=tmp_path, now=NOW)
        hooks = Hooks()
        c.attach_hooks(hooks)
        c.no_prices_goodbye_said()
        for _ in range(5):
            await asyncio.sleep(0)
        return c, hooks

    c, hooks = asyncio.run(run())
    data = json.loads(c.report_path.read_text(encoding="utf-8"))
    assert data["outcome"] == "not_ordered" and "clear prices" in data["reason"]
    assert hooks.log == [("hangup",)]
