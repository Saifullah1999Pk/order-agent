import pytest

import order_agent.controller.nudge as nudge

NAMES = ["should_nudge", "NudgeTracker", "NudgeScheduler", "NUDGE_TEXT", "MAX_NUDGES", "NUDGE_DELAY_SECS"]


@pytest.mark.parametrize("name", NAMES)
def test_name_lives_in_controller(name):
    assert hasattr(nudge, name)


# --- the nudge text by mode (menu mode before a plan must not push the agent to name a dish)

MENU_NUDGE = "You said nothing. Continue the call: answer the restaurant or ask what they have that fits your goal."


class _Hooks:
    def __init__(self):
        self.injected = []

    async def inject(self, text):
        self.injected.append(text)

    async def hangup(self):
        pass


async def _no_sleep(_secs):
    pass


async def _nudge_text(controller) -> str:
    import asyncio

    controller.llm_turn_started()  # a new LLM run, as after the restaurant spoke
    decision = controller.llm_turn_ended("")
    assert decision.nudge
    for _ in range(5):
        await asyncio.sleep(0)
    assert controller._hooks.injected[-1] == decision.text
    return decision.text


async def test_nudge_text_by_mode(brief, make_brief, tmp_path):
    from decimal import Decimal

    from order_agent.jobs.restaurant_order.call import CallController

    assert nudge.NUDGE_TEXT == "You said nothing. Continue the call: answer the restaurant or state your order."
    fixed = CallController(brief, reports_dir=tmp_path, hooks=_Hooks(), sleep=_no_sleep)
    assert await _nudge_text(fixed) == nudge.NUDGE_TEXT

    menu = CallController(make_brief(wanted=[], goal="BBQ dinner for two", budget_pkr=Decimal("3000")),
                          reports_dir=tmp_path, hooks=_Hooks(), sleep=_no_sleep)
    assert await _nudge_text(menu) == MENU_NUDGE
    menu.session.agent_said("What do you have in BBQ, and the prices?")
    menu.restaurant_spoke("We have chicken tikka boti nine hundred and naan fifty")
    menu.restaurant_spoke("No delivery fee, no tax and no minimum order.")
    assert (await menu.perform("set_fees", {"delivery_fee_pkr": 0, "tax_pkr": 0})).ok
    assert (await menu.perform("set_minimum_order", {"minimum_pkr": 0})).ok
    assert await _nudge_text(menu) == MENU_NUDGE  # no plan yet: still ask what they have
    outcome = await menu.perform("plan_order", {"items": [{"name": "chicken tikka boti", "quantity": 2, "unit_price_pkr": 900}]})
    assert outcome.ok, outcome.message
    assert await _nudge_text(menu) == nudge.NUDGE_TEXT  # after the plan: state your order
