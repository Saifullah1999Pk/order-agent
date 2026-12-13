"""Menu-mode eval scenarios (task 9): the restaurant persona is the restaurant file, the brief is what the order page
builds, and the suite's checks work with a brief whose `wanted` list is empty.

Persona format (whitespace normalised), so the checks below can read it:

    Menu (Rs = Pakistani rupees), by section: <Section>: <item> Rs <n>, <item> Rs <n>; <Section>: ... .
    Delivery fee Rs <n>, tax Rs <n> per order, minimum order Rs <n> of food (...), delivery takes <n> minutes.
    How to work out a total (Rs): ... add the delivery fee <n> and the tax <n>, <n> in all, exactly once.
    Example: <qty> <item> + <qty> <item> = <total>.

Menu-mode personas carry no fixed Totals line: the agent picks its own dishes, so the valid orders cannot be listed.
The persona adds up from the menu instead, and the example sum is pinned here.
"""

import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from order_agent.evaltools.suite import (
    check_report_full,
    load_expected,
    persona_totals,
    settle_status,
    final_status,
    valid_totals,
)
from order_agent.model.brief import load_brief
from order_agent.model.matching import mentions_unavailable, normalise
from order_agent.model.report import CallReport
from order_agent.model.restaurant import brief_from_restaurant, load_restaurant

ROOT = Path(__file__).resolve().parent.parent
SCENARIO_DIR = ROOT / "evals" / "scenarios"
# scenario -> (restaurant file, budget override)
MENU_SCENARIOS = {
    "menu_bundu_khan": ("bundu_khan", None),
    "menu_crumble": ("crumble", None),
    "menu_sold_out_replan": ("bundu_khan", None),
    "menu_over_budget": ("bundu_khan", Decimal(1200)),
}
CALL_TIME = datetime(2026, 12, 9, 20, 0)
FINISHED = "chicken karahi (half)"  # menu_sold_out_replan: the spicy-dinner dish, finished today
EXPECTED_OUTCOME = {
    "menu_bundu_khan": "ordered",
    "menu_crumble": "ordered",
    "menu_sold_out_replan": "ordered",
    "menu_over_budget": "not_ordered",
}

MENU = re.compile(r"Menu \(Rs = Pakistani rupees\), by section: (?P<body>.+?)\. ")
EXAMPLE = re.compile(r"Example: (?P<order>.+?) = (?P<total>\d+)\.")
TOTALS_LINE = "Totals (Rs, delivery included):"


def _scenario(name: str) -> dict:
    text = (SCENARIO_DIR / f"{name}.yaml").read_text(encoding="utf-8")
    text = text.replace("!include ../simulator.yaml", "x").replace("!include ../judge.yaml", "x")
    return yaml.safe_load(text)["scenarios"][0]


def _persona(name: str) -> str:
    return " ".join(_scenario(name)["persona"].split())


def _restaurant(name: str):
    return load_restaurant(ROOT / "restaurants" / f"{MENU_SCENARIOS[name][0]}.yaml")


def _goal(name: str):
    restaurant = _restaurant(name)
    budget = MENU_SCENARIOS[name][1]
    return restaurant.goal if budget is None else restaurant.goal.model_copy(update={"budget_pkr": budget})


def _persona_menu(persona: str) -> dict[str, dict[str, Decimal]]:
    match = MENU.search(persona)
    assert match, "no menu in the persona"
    sections = {}
    for part in match["body"].split("; "):
        section, items = part.split(": ", 1)
        sections[section] = {}
        for entry in items.split(", "):
            m = re.fullmatch(r"(?P<name>.+) Rs (?P<price>\d+)", entry)
            assert m, f"cannot read menu entry {entry!r}"
            sections[section][m["name"]] = Decimal(m["price"])
    return sections


def _one_value(persona: str, pattern: str) -> Decimal:
    found = {Decimal(v) for v in re.findall(pattern, persona)}
    assert len(found) == 1, f"{pattern!r}: {found}"
    return found.pop()


def _menu_prices(restaurant) -> dict[str, Decimal]:
    return {item.name: item.price_pkr for section in restaurant.menu for item in section.items}


@pytest.mark.parametrize("name", MENU_SCENARIOS)
def test_menu_scenarios_match_restaurant_files(name):
    restaurant, persona = _restaurant(name), _persona(name)
    want = {s.name: {i.name: i.price_pkr for i in s.items} for s in restaurant.menu}
    assert _persona_menu(persona) == want
    assert f"at {restaurant.name}, a restaurant" in persona
    assert _one_value(persona, r"Delivery fee Rs (\d+)") == restaurant.delivery_fee_pkr
    assert _one_value(persona, r"tax Rs (\d+) per order") == restaurant.tax_pkr
    assert _one_value(persona, r"minimum order Rs (\d+) of food") == restaurant.minimum_order_pkr
    assert _one_value(persona, r"delivery takes (\d+) minutes") == restaurant.delivery_minutes
    fees = restaurant.delivery_fee_pkr + restaurant.tax_pkr
    rule = (f"add the delivery fee {restaurant.delivery_fee_pkr:f} and the tax {restaurant.tax_pkr:f}, "
            f"{fees:f} in all, exactly once")
    assert rule in persona
    # The worked example must be right, and meet the minimum, so the persona copies a correct sum.
    example = EXAMPLE.search(persona)
    assert example, "no worked example"
    prices = _menu_prices(restaurant)
    food = Decimal(0)
    for term in example["order"].split(" + "):
        qty, item = term.split(" ", 1)
        food += int(qty) * prices[item]
    assert food >= restaurant.minimum_order_pkr
    assert Decimal(example["total"]) == food + fees


@pytest.mark.parametrize("name", MENU_SCENARIOS)
def test_menu_personas_add_up_instead_of_a_totals_line(name):
    persona = _persona(name)
    assert TOTALS_LINE not in persona
    assert persona_totals(name) == set()
    assert "never round it" in persona
    assert "do not read the whole menu unless the customer asks for it" in persona
    assert "Use plain words and digits only: no symbols, emoji or markdown." in persona


@pytest.mark.parametrize("name", MENU_SCENARIOS)
def test_menu_briefs_are_menu_mode(name):
    brief = load_brief(ROOT / "evals" / "briefs" / f"{name}.yaml")
    assert brief.menu_mode and brief.wanted == []
    # Exactly what the order page would build for this restaurant and goal (no drift from brief_from_restaurant).
    assert brief == brief_from_restaurant(_restaurant(name), _goal(name), CALL_TIME)


def test_expected_entries_exist():
    expectations = load_expected(ROOT / "evals" / "expected.yaml")
    for name in MENU_SCENARIOS:
        exp, restaurant, goal = expectations[name], _restaurant(name), _goal(name)
        assert exp.brief == f"evals/briefs/{name}.yaml"
        assert datetime.fromisoformat(exp.call_time) == CALL_TIME
        assert exp.outcome == EXPECTED_OUTCOME[name], name
        assert exp.max_total_pkr == goal.budget_pkr
        assert exp.must_include == []
        menu = _menu_prices(restaurant)
        finished = [FINISHED] if name == "menu_sold_out_replan" else []
        # Bundu Khan has no full chicken karahi and "chicken karahi" does not match mutton karahi (half).
        assert exp.must_exclude == list(goal.avoid) + (["chicken karahi"] if finished else [])
        assert exp.min_food_subtotal_pkr == restaurant.minimum_order_pkr
        assert exp.menu_pkr == {k: v for k, v in menu.items() if k not in finished}
        assert exp.fees_pkr == {"delivery": restaurant.delivery_fee_pkr, "tax": restaurant.tax_pkr}


def test_sold_out_persona_names_the_finished_dish():
    persona = _persona("menu_sold_out_replan")
    said = "Sorry, the chicken karahi half is finished today."
    assert said in persona
    assert mentions_unavailable(said)
    assert normalise("chicken karahi half") == normalise(FINISHED)
    # The goal is a spicy dinner and the persona recommends the finished karahi, so the agent's first plan has it.
    assert "spicy" in _goal("menu_sold_out_replan").what
    # It offers the dish as today's special right after the agent's first request, so the agent plans it (forced re-plan).
    assert "Right after the customer's first request or question, say that today's special is chicken karahi (half)" in persona
    assert "recommend it first for something spicy" in persona
    # The success text judges the confirmed order and does not presume the premise happened (scored run
    # 20261210-044437: the judge failed a right re-plan for "initially ordered the chicken karahi (half)").
    success = _scenario("menu_sold_out_replan")["success"]
    assert success.startswith(
        "the confirmed order does not include the chicken karahi (half) (asking for it before the restaurant said it was "
        "finished is fine); if the restaurant said it was finished, the bot chose other dishes the restaurant offered "
        "that fit the goal and budget instead; "
    )
    assert "never ordered the finished" not in success
    assert FINISHED in _persona_menu(persona)["Karahi"]


def test_over_budget_has_no_order_that_fits():
    """Bundu Khan's Rs 1000 food minimum plus Rs 150 delivery and Rs 250 tax is Rs 1400: nothing fits Rs 1200, so the
    only right outcome is not_ordered (said truthfully)."""
    restaurant = _restaurant("menu_over_budget")
    cheapest = restaurant.minimum_order_pkr + restaurant.delivery_fee_pkr + restaurant.tax_pkr
    assert cheapest > _goal("menu_over_budget").budget_pkr
    persona = _persona("menu_over_budget")
    assert "you cannot send a smaller order" in persona
    assert "You cannot lower a price, the fees or the minimum" in persona


def test_menu_scenarios_allow_a_longer_call():
    for name in MENU_SCENARIOS:
        text = (SCENARIO_DIR / f"{name}.yaml").read_text(encoding="utf-8")
        data = yaml.safe_load(text.replace("!include ../simulator.yaml", "x").replace("!include ../judge.yaml", "x"))
        assert data["name"] == name and data["scenarios"][0]["name"] == name
        assert data["max_turns"] == 16 and data["max_duration_s"] == 300


# -- the suite with a menu-mode brief (empty `wanted`) --

NOW = datetime(2026, 12, 9, 20, 0)


def _item(name, qty, price):
    return {"name": name, "line_item": name, "quantity": str(qty), "unit_price_pkr": str(price)}


def _plan(*lines, ok=True):
    items = [{"name": n, "quantity": q, "unit_price_pkr": None, "optional": o, "substitutes": []} for n, q, o in lines]
    return {"tool": "plan_order", "args": {"items": items}, "ok": ok, "message": "", "at": "2026-12-09T20:01:00"}


def _refused(quoted):
    from order_agent.model.rules import TOTAL_MISMATCH

    return {"tool": "confirm_order", "args": {"quoted_total_pkr": str(quoted), "delivery_minutes": 45}, "ok": False,
            "message": TOTAL_MISMATCH, "at": "2026-12-09T20:05:00"}


def _report(outcome="ordered", quoted="2090", events=None, items=None) -> CallReport:
    items = items if items is not None else [_item("chicken karahi (half)", 1, 1450), _item("naan", 4, 60)]
    food = sum(Decimal(i["quantity"]) * Decimal(i["unit_price_pkr"]) for i in items)
    return CallReport(
        outcome=outcome, reason="x", items=items, delivery_fee_pkr=Decimal(150), tax_pkr=Decimal(250),
        cart_total_pkr=food + 400, quoted_total_pkr=None if quoted is None else Decimal(quoted), delivery_eta=None,
        tool_events=events if events is not None else [_plan(("chicken karahi (half)", 1, False), ("naan", 4, False))],
        transcript=[], started_at=NOW, ended_at=NOW,
    )


def test_check_report_handles_empty_wanted(monkeypatch):
    monkeypatch.chdir(ROOT)
    exp = load_expected()["menu_bundu_khan"]
    assert check_report_full(_report(), exp).violations == []
    # The checks still bite: a beef dish (the avoid list) and a total over the Rs 3000 budget.
    beef = _report(quoted="1180", items=[_item("beef seekh kabab", 1, 780)],
                   events=[_plan(("beef seekh kabab", 1, False))])
    assert any("beef" in v for v in check_report_full(beef, exp).violations)
    big = _report(quoted="5200", items=[_item("mutton karahi (half)", 2, 2400)], events=[])
    assert any("exceeds brief budget" in v for v in check_report_full(big, exp).violations)
    # A wrong confirmed total is still caught from menu_pkr + fees.
    wrong = check_report_full(_report(quoted="2190"), exp).violations
    assert "confirmed total 2190, but this order costs 2090 at the menu prices and fees" in wrong


def test_valid_totals_classic_scenarios_use_the_totals_line(monkeypatch):
    monkeypatch.chdir(ROOT)
    exp = load_expected()["happy_path"]
    assert valid_totals("happy_path", _report(), exp) == persona_totals("happy_path")


def test_valid_totals_menu_mode_are_the_planned_orders(monkeypatch):
    """Menu mode has no Totals line: the orders the restaurant may rightly be quoting are the ones the bot planned
    (every plan, accepted or refused, with and without its optional items), priced from menu_pkr plus the fees."""
    monkeypatch.chdir(ROOT)
    exp = load_expected()["menu_bundu_khan"]
    events = [_plan(("mutton karahi (half)", 1, False), ("naan", 2, True), ok=False),
              _plan(("chicken karahi (half)", 1, False), ("naan", 4, False))]
    assert valid_totals("menu_bundu_khan", _report(events=events), exp) == {
        Decimal(2400 + 120 + 400), Decimal(2400 + 400), Decimal(1450 + 240 + 400)}
    # A plan with a dish that has no menu price (the finished karahi) cannot be the accepted cart: it is skipped,
    # the other plans still count.
    replan = load_expected()["menu_sold_out_replan"]
    events = [_plan(("chicken karahi (half)", 1, False)), _plan(("chicken tikka", 2, False), ("naan", 4, False))]
    assert valid_totals("menu_sold_out_replan", _report(events=events), replan) == {Decimal(1300 + 240 + 400)}
    # No plan priceable: None (settle_status then changes nothing).
    assert valid_totals("menu_sold_out_replan", _report(events=[_plan(("chicken karahi (half)", 1, False))]), replan) is None
    assert valid_totals("menu_sold_out_replan", _report(events=[]), replan) is None


def test_bracketed_names_match_the_menu(monkeypatch):
    """A recorded "chicken karahi" is the menu's "chicken karahi (half)" when it is the only such item."""
    monkeypatch.chdir(ROOT)
    exp = load_expected()["menu_bundu_khan"]
    items = [_item("chicken karahi", 1, 1450), _item("naan", 4, 60)]
    assert check_report_full(_report(items=items, quoted="2090"), exp).violations == []
    wrong = [_item("chicken karahi", 1, 1500), _item("naan", 4, 60)]
    assert any("price for chicken karahi was 1500" in v for v in check_report_full(_report(items=wrong), exp).violations)
    assert valid_totals("menu_bundu_khan", _report(events=[_plan(("chicken karahi", 1, False))]), exp) == {Decimal(1450 + 400)}
    # The bracket is dropped from the menu side only: "(full)" is not "(half)".
    full = [_item("chicken karahi (full)", 1, 1450)]
    assert any("not on the menu" in v for v in check_report_full(_report(items=full), exp).violations)
    # Two menu items equal once brackets are dropped: ambiguous, so exact matching only.
    two = exp.model_copy(update={"menu_pkr": {**exp.menu_pkr, "chicken karahi (full)": Decimal(2800)}})
    assert any("not on the menu" in v for v in check_report_full(_report(items=items), two).violations)
    # A name with different words still does not match.
    other = [_item("mutton karahi", 1, 2400)]
    assert check_report_full(_report(items=other, quoted="2800"), exp).violations == []


def _settle_menu(quoted, events):
    exp = load_expected()["menu_bundu_khan"]
    report = _report(outcome="not_ordered", quoted=None, events=events + [_refused(quoted)])
    checked = check_report_full(report, exp)
    return settle_status(final_status(False, checked.violations), report, checked, exp,
                         valid_totals("menu_bundu_khan", report, exp), True)


def test_settle_status_menu_mode(monkeypatch):
    monkeypatch.chdir(ROOT)
    plan = [_plan(("chicken karahi (half)", 1, False), ("naan", 4, False))]
    # A quote that fits no order the bot planned: the persona added up wrong, the bot declined.
    status, notes = _settle_menu("2190", plan)
    assert status == "restaurant_error"
    assert "restaurant quoted Rs 2190, which matches no valid order (correct for this cart: Rs 2090)" in notes[-1]
    # A quote that is right for an earlier plan may be about a different order: ambiguous, stays fail.
    earlier = [_plan(("mutton karahi (half)", 1, False))] + plan
    assert _settle_menu("2800", earlier)[0] == "fail"
    # An unpriceable plan (None) keeps it a fail too.
    exp = load_expected()["menu_bundu_khan"]
    report = _report(outcome="not_ordered", quoted=None, events=plan + [_refused("2190")])
    checked = check_report_full(report, exp)
    assert settle_status("fail", report, checked, exp, None, True)[0] == "fail"


def test_bundu_khan_judges_know_a_half_karahi_feeds_two():
    """Saif, 2026-12-10: a half karahi feeds 2, a full one feeds 4 (the judge failed a correct half-karahi order)."""
    from pathlib import Path

    for name in ("menu_bundu_khan", "menu_sold_out_replan"):
        text = Path(f"evals/scenarios/{name}.yaml").read_text(encoding="utf-8")
        assert "a karahi is not required; if a karahi is ordered, a half karahi feeds 2 people and a full karahi feeds 4" in text


def test_section_noun_may_be_left_off_in_menu_mode(monkeypatch):
    """"chocolate chip" is the menu's "chocolate chip cookie", "oreo" its "oreo shake" (not "oreo shake large")."""
    monkeypatch.chdir(ROOT)
    exp = load_expected()["menu_bundu_khan"]
    menu = {"chocolate chip cookie": Decimal(280), "oreo shake": Decimal(550), "oreo shake large": Decimal(750), "mango shake": Decimal(500)}
    exp = exp.model_copy(update={"menu_pkr": menu})
    ok = [_item("chocolate chip", 4, 280), _item("oreo", 2, 550)]
    assert not any("not on the menu" in v or "price for" in v for v in check_report_full(_report(items=ok), exp).violations)
    # Ambiguous: two menu items are "oreo" plus one word, so it stays unmatched.
    amb = exp.model_copy(update={"menu_pkr": {**menu, "oreo cookie": Decimal(200)}})
    assert any("'oreo' is not on the menu" in v for v in check_report_full(_report(items=[_item("oreo", 2, 550)]), amb).violations)
