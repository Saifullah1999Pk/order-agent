import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from order_agent.jobs.restaurant_order.prompt import build_system_prompt
from order_agent.model.brief import load_brief
from order_agent.model.restaurant import brief_from_restaurant, load_restaurant


def test_prompt_contains_rules(brief):
    prompt = build_system_prompt(brief)
    for text in (
        "2500",
        "chicken biryani",
        "chicken karahi",
        "seafood",
        "21:00",
        "House 12, Street 4, F-7/2, Islamabad",
        brief.customer_name,
    ):
        assert text in prompt


def test_prompt_forbids_inventing(brief):
    prompt = build_system_prompt(brief)
    assert "Never state a price or item the restaurant did not say" in prompt
    assert "use the tools" in prompt


def test_prompt_mentions_spoken_style(brief):
    prompt = build_system_prompt(brief)
    assert "short" in prompt
    assert "no lists or markdown" in prompt


def test_prompt_quote_fidelity(brief):
    prompt = build_system_prompt(brief)
    assert "quoted_total_pkr must be exactly the number the restaurant said" in prompt
    assert "never correct the quote yourself" in prompt
    assert "ask them to check" in prompt


def test_prompt_states_order_right_after_greeting(brief):
    prompt = build_system_prompt(brief)
    assert "right after the greeting, say clearly what you would like" in prompt.lower()
    assert "then ask about availability and prices" in prompt.lower()


def test_prompt_asks_fees_and_minimum_once_together(brief):
    prompt = build_system_prompt(brief).lower()
    assert "ask about the delivery fee, tax and minimum order once, together" in prompt
    assert "do not ask the same question twice" in prompt


def test_prompt_does_not_reask_known_no_tax_or_minimum(brief):
    prompt = build_system_prompt(brief).lower()
    assert "even briefly (for example 'no tax, no minimum, 150 delivery'), record them and do not ask about them again" in prompt
    assert "ask 'is there a delivery fee, and how much is it?' on its own" in prompt  # a bare "no" does not tell the fee (runs 1-3)
    assert "give them once; repeat them only if the restaurant asks" in prompt


def test_prompt_says_a_substitutes_quantity_and_no_guessed_minimum_items(brief):
    prompt = build_system_prompt(brief).lower()
    assert "when you accept a substitute, say how many you want" in prompt
    assert "never ask for extra items to reach a minimum order on your own guess" in prompt


def test_prompt_asks_total_and_time_once_items_agreed(brief):
    prompt = build_system_prompt(brief).lower()
    assert "once the items are agreed, ask for the total and the delivery time, then confirm" in prompt


def test_prompt_add_item_only_with_stated_price(brief):
    prompt = build_system_prompt(brief).lower()
    assert "give add_item a price only when the restaurant said that item's price" in prompt
    assert "never guess or work out a price" in prompt


def test_prompt_refusal_guidance_matches_rules(brief):
    prompt = build_system_prompt(brief)
    assert "smaller quantity" not in prompt
    assert "never lower a quantity" in prompt
    over = prompt.index("is over budget")
    tail = prompt[over:]
    assert tail.index("optional") < tail.index("substitute") < tail.index("not_ordered")
    minimum = prompt.index("is under the minimum order")
    assert "add optional items" in prompt[minimum : minimum + 300]


def test_prompt_follows_named_minimum_shortfall(brief):
    from order_agent.jobs.restaurant_order.prompt import build_system_prompt

    text = build_system_prompt(brief)
    assert "ask the restaurant for exactly that, then record it with add_item after they agree" in text
    assert "add exactly that" not in text


def test_prompt_minimum_guidance_is_honest_about_budget(brief):
    text = build_system_prompt(brief)
    assert "never invent" in text.lower()
    assert "has already checked the budget" not in text
    assert "if it only says to ask a price, ask" in text
    assert "follow the next result" in text


def test_prompt_forbids_bending_prices_to_match_total(brief):
    prompt = build_system_prompt(brief)
    assert "never change prices, fees or items to make a total match" in prompt


def test_the_bot_may_say_a_total_only_when_a_tool_result_gives_it(brief):
    """Saif's browser call (2026-12-06): the code's total is said when the restaurant's is wrong."""
    p = build_system_prompt(brief)
    assert "Never state a total you worked out yourself; say a total only when a tool result gives it to you" in p
    assert "confirm_order's result gives you the exact line to say" in p
    assert "ask them to itemise" not in p


def test_prompt_total_only_rule(brief):
    prompt = build_system_prompt(brief)
    assert "do not work out item prices from it" in prompt
    assert "add the items without a price and confirm with their total" in prompt
    assert "Never invent a price or a fee" in prompt
    assert "set_price" in prompt


def test_prompt_no_derived_prices_or_guessed_fees(brief):
    prompt = build_system_prompt(brief)
    assert "never by dividing or subtracting from a total" in prompt
    assert "Only record fees the restaurant stated" in prompt
    assert "a bare 'no' to a combined question" in prompt


def test_prompt_asks_for_item_readback_and_forbids_own_totals(brief):
    prompt = build_system_prompt(brief).lower()
    assert "read your items back with their quantities, together with the total and the delivery time" in prompt
    assert "pass what the restaurant read back as restaurant_items" in prompt
    assert "never state a total you worked out yourself" in prompt
    assert "if the restaurant's read-back or total differs from your order, say so politely and ask them to check" in prompt


def test_prompt_declines_pushed_items_out_loud(brief):
    prompt = build_system_prompt(brief).lower()
    assert "if the restaurant suggests or pushes an item you did not ask for" in prompt
    assert "politely say no thank you in your next reply, every time" in prompt


def test_prompt_total_including_delivery_is_not_a_fee(brief):
    prompt = build_system_prompt(brief).lower()
    assert "a total alone, a total 'including delivery', or a bare 'no' to a combined question" in prompt
    assert "does not tell you the delivery fee" in prompt


def test_prompt_asks_only_about_brief_items_and_listed_substitutes(brief):
    prompt = build_system_prompt(brief).lower()
    assert "ask only about the items in your brief and their listed substitutes" in prompt
    assert "do not ask for other dishes" in prompt


def test_prompt_lets_set_fees_take_one_fee_alone(brief):
    prompt = build_system_prompt(brief)
    assert "leave the delivery fee out of set_fees unless they clearly say there is none" in prompt
    assert "set_fees takes the fee or the tax on its own" in prompt



ROOT = Path(__file__).resolve().parent.parent


def _bundu_khan():
    restaurant = load_restaurant(ROOT / "restaurants" / "bundu_khan.yaml")
    return restaurant, brief_from_restaurant(restaurant, restaurant.goal, datetime(2026, 12, 9, 20, 0))


def test_fixed_prompt_unchanged():
    snapshot = (ROOT / "tests" / "data" / "fixed_prompt_example.txt").read_bytes()
    assert build_system_prompt(load_brief(ROOT / "briefs" / "example.yaml")).encode("utf-8") == snapshot


def test_menu_prompt_mentions_goal_and_restaurant():
    restaurant, brief = _bundu_khan()
    prompt = build_system_prompt(brief)
    assert f"phoning {restaurant.name} to place a delivery order" in prompt
    assert f"Your goal: {restaurant.goal.what}" in prompt
    for text in ("3000 PKR", "beef", "22:00", "House 12, Street 4, F-7/2, Islamabad", "0300-0000000", "Ali Raza"):
        assert text in prompt
    assert "What do you have in BBQ, and the prices?" in prompt
    assert "Do not ask them to read out the whole menu" in prompt
    assert "plan_order" in prompt
    assert "What you want:" not in prompt  # no fixed list in menu mode
    assert "say clearly what you would like: the items and quantities from your brief" not in prompt
    # the shared rules are reused, not forked
    assert "Never state a price or item the restaurant did not say." in prompt
    assert "quoted_total_pkr must be exactly the number the restaurant said" in prompt
    assert prompt.endswith("Say numbers the way people say them aloud.")


def _menu_prompt_for(file_name: str):
    restaurant = load_restaurant(ROOT / "restaurants" / file_name)
    brief = brief_from_restaurant(restaurant, restaurant.goal, datetime(2026, 12, 9, 20, 0))
    return restaurant, build_system_prompt(brief)


@pytest.mark.parametrize("file_name", ["bundu_khan.yaml", "crumble.yaml"])
def test_menu_prompt_has_no_menu_items(file_name):
    restaurant, prompt = _menu_prompt_for(file_name)
    prompt = prompt.lower()
    names = restaurant.item_names()
    # also the dish without its size or variant, e.g. "chicken karahi" from "chicken karahi (half)"
    names += [re.sub(r"\s*\([^)]*\)", "", name).strip() for name in names]
    present = [name for name in names if name.lower() in prompt]
    assert present == []


@pytest.mark.parametrize("file_name", ["bundu_khan.yaml", "crumble.yaml"])
def test_no_sample_label_reaches_the_agent(file_name):
    restaurant, prompt = _menu_prompt_for(file_name)
    assert "sample" not in restaurant.name.lower()
    assert "sample" not in prompt.lower()


OVER_BUDGET_REPLAN = ("If a tool says your order is over budget, call plan_order again with fewer or cheaper items the "
                      "restaurant offered before giving up: a new plan is not asking for fewer than your brief.")
FEES_BEFORE_PLAN = ("- Then, before your plan, ask about the delivery fee, tax and minimum order once, together, in a single "
                    "question, as the rule on them below says, and record what they say: your plan must fit your budget "
                    "with the delivery fee and tax. Then choose items and quantities that fit your goal and budget,")


def test_menu_prompt_asks_fees_before_the_plan(brief):
    """Scored run 20261210-044437 menu_bundu_khan: the agent planned 2890 of food against a Rs 3000 budget before it
    knew the Rs 400 delivery fee and tax. The fixed prompt is unchanged (snapshot)."""
    _, menu = _menu_prompt_for("bundu_khan.yaml")
    assert FEES_BEFORE_PLAN in menu
    # in the opening, after asking what they have and before plan_order
    assert menu.index("ask what they have that fits your goal") < menu.index(FEES_BEFORE_PLAN) < menu.index("call plan_order with each name")
    # the shared single-question rule is still there, word for word
    assert "- Ask about the delivery fee, tax and minimum order once, together, in a single question." in menu
    assert "before your plan, ask about the delivery fee" not in build_system_prompt(brief)


def test_over_budget_replan_rule_only_in_menu_mode(brief):
    _, menu = _menu_prompt_for("bundu_khan.yaml")
    assert OVER_BUDGET_REPLAN in menu
    assert OVER_BUDGET_REPLAN not in build_system_prompt(brief)
    assert "plan_order" not in build_system_prompt(brief)


def test_menu_substitute_example_names_no_dish(brief):
    _, menu = _menu_prompt_for("bundu_khan.yaml")
    assert "say how many you want, for example 'two of those'." in menu
    assert "two chicken karahi" not in menu
    assert "for example 'two chicken karahi'" in build_system_prompt(brief)  # the fixed prompt keeps its example


def test_menu_prompt_shares_every_fixed_rule_but_the_list_ones(brief, make_brief):
    """Every 'How to run the call' rule of the fixed prompt is in the menu prompt word for word, except the four
    that would be false before a plan exists (each keeps its shared text apart from the swapped part)."""
    fixed = build_system_prompt(brief)
    menu = build_system_prompt(make_brief(wanted=[], goal="BBQ dinner for two", restaurant="Bundu Khan",
                                          budget_pkr=Decimal("3000")))
    rules = fixed.split("How to run the call:\n")[1].split("\n\nSpeaking style:")[0].split("\n")
    missing = [rule for rule in rules if rule not in menu]
    assert len(missing) == 4, missing
    assert missing[0].startswith("- Right after the greeting, say clearly what you would like")
    assert missing[1].startswith("- Never state a price or item the restaurant did not say.")
    assert missing[2].startswith("- Ask only about the items in your brief")
    assert missing[3].startswith("- If the restaurant suggests or pushes an item you did not ask for")
    # the shared parts of the swapped rules are still there (the total-only clause differs by mode too: fix round 1)
    before, after = missing[1].split(" " + FIXED_PRICE_ASK)
    shared, total_only = before.split(" If the restaurant gives only a total")
    assert shared in menu and after in menu
    assert "After your plan, if the restaurant gives only a total" + total_only in menu  # kept for after the plan
    assert missing[3].removeprefix("- If") in menu


FIXED_PRICE_ASK = "Ask for item prices only when a minimum order applies or they offer them."
MENU_PRICE_ASK = ("Before your plan, ask the prices of the items that might fit your goal: you need them to fit your "
                  "budget. After your plan, ask for item prices only when a minimum order applies or they offer them.")
MENU_PUSHED = ("- Before your plan, an item the restaurant suggests that fits your goal is fine to consider; after your "
               "plan, if the restaurant suggests or pushes an item you did not ask for, politely say no thank you")


def test_price_ask_rule_by_mode(brief):
    _, menu = _menu_prompt_for("bundu_khan.yaml")
    fixed = build_system_prompt(brief)
    assert FIXED_PRICE_ASK in fixed and MENU_PRICE_ASK not in fixed
    assert MENU_PRICE_ASK in menu and FIXED_PRICE_ASK not in menu
    assert f"confirm with their total. {FIXED_PRICE_ASK} If they later state" in fixed
    assert f"confirm with their total. {MENU_PRICE_ASK} If they later state" in menu  # the same place


def test_pushed_item_rule_by_mode(brief):
    _, menu = _menu_prompt_for("bundu_khan.yaml")
    fixed = build_system_prompt(brief)
    assert MENU_PUSHED in menu and "fine to consider" not in fixed
    assert "\n- If the restaurant suggests or pushes an item you did not ask for, politely say no thank you" in fixed
    assert "\n- If the restaurant suggests" not in menu
    assert MENU_PUSHED + " in your next reply, every time they offer it, then carry on with your order." in menu




PLAN_BEFORE_ORDER = ("- Do not say what you will order until plan_order accepts your plan. First ask what they have that fits "
                     "your goal, the prices of the items you might choose, and the delivery fee, tax and minimum order; then "
                     "call plan_order with the prices they said. Once it is accepted, say your whole order once.")


def test_menu_prompt_plans_before_stating_order(brief):
    """Saif's live calls 2026-12-10: the agent planned without prices and said its order before asking them."""
    _, menu = _menu_prompt_for("bundu_khan.yaml")
    assert PLAN_BEFORE_ORDER in menu
    # right after the opening question, before the plan_order how-to
    assert menu.index("Do not name a dish they have not mentioned") < menu.index(PLAN_BEFORE_ORDER) < menu.index(FEES_BEFORE_PLAN)
    # every planned item carries the price the restaurant said; nothing says to plan without one
    assert "call plan_order with each name exactly as the restaurant said it and the price the restaurant said for each item." in menu
    assert "a price only if the restaurant said that item's price" not in menu
    # the order is said once, after the plan is accepted
    assert "Once plan_order accepts your plan, it is your order" in menu
    assert "Say your whole order to the restaurant once, then add each item with add_item." in menu
    assert "Say your order to the restaurant, then add" not in menu
    assert "Do not say what you will order" not in build_system_prompt(brief)  # the fixed prompt is unchanged


MENU_TOTAL_ONLY = ("Before your plan, if they give only a total or a price for several, ask the price of one of each item "
                   "you might choose.")


def test_menu_prompt_asks_one_price_when_given_only_a_total(brief):
    """Fix round 1: before a plan, 'add the items without a price and confirm with their total' cannot happen."""
    _, menu = _menu_prompt_for("bundu_khan.yaml")
    assert f"never guess or work out a price. {MENU_TOTAL_ONLY} After your plan, if the restaurant gives only a total" in menu
    assert MENU_TOTAL_ONLY not in build_system_prompt(brief)


def test_address_and_number_come_before_confirm_order():
    """voiceregress, calls 20261217-123240 and 20261218-154424: with the total and time heard, the agent called
    confirm_order before giving them, and was refused (40 of 40 replays). Both kinds of brief get the rule."""
    for brief in (load_brief(ROOT / "briefs" / "example.yaml"), _bundu_khan()[1]):
        prompt = build_system_prompt(brief)
        assert "Before you call confirm_order, the restaurant must have heard your delivery address and callback number" in prompt
        assert "call confirm_order only in a later turn" in prompt
