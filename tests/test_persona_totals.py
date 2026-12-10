"""Every scenario persona carries a precomputed totals line, so the simulated restaurant never adds up itself.

This test pins the Totals line figures (not the prose menu elsewhere in the persona) to
evals/expected.yaml. Fixed format, one occurrence per persona (whitespace is normalised, so it may wrap):

    Totals (Rs, delivery included): <order> = <total>; <order> = <total> (below the minimum). When you quote a total, use these exact figures; never add it up yourself.

where <order> is `<qty> <item name>` terms joined by " + " (for example `2 chicken biryani + 1 raita`).
The total is the sum of qty x menu_pkr unit price for each term plus the delivery and tax from
fees_pkr, both read from evals/expected.yaml for that scenario. In the two minimum-order scenarios a
figure whose food subtotal is under the minimum must end with " (below the minimum)" and no other
figure may. The check recomputes every figure and reports each mismatch.
"""

import re
from decimal import Decimal
from pathlib import Path

import yaml

from order_agent.evaltools.suite import load_expected

SCENARIO_DIR = Path(__file__).parent.parent / "evals" / "scenarios"
MINIMUM_FOOD_PKR = {"minimum_reachable": Decimal(2200), "minimum_unreachable": Decimal(3000)}
TOTALS = re.compile(
    r"Totals \(Rs, delivery included\): (?P<body>.+?)\. When you quote a total, use these exact figures; never add it up yourself\."
)
CLAUSE = re.compile(r"^(?P<order>.+?) = (?P<figure>\d+)(?P<below> \(below the minimum\))?$")
TERM = re.compile(r"^(?P<qty>\d+) (?P<name>[a-z ]+?)$")


def _persona(name: str) -> str:
    text = (SCENARIO_DIR / f"{name}.yaml").read_text(encoding="utf-8")
    text = text.replace("!include ../simulator.yaml", "x").replace("!include ../judge.yaml", "x")
    return " ".join(yaml.safe_load(text)["scenarios"][0]["persona"].split())


def _food(expected, order: str) -> Decimal:
    food = Decimal(0)
    for term in order.split(" + "):
        m = TERM.match(term.strip())
        assert m, f"cannot parse term {term!r}"
        assert m["name"] in expected.menu_pkr, f"{m['name']!r} is not in menu_pkr"
        food += int(m["qty"]) * expected.menu_pkr[m["name"]]
    return food


def problems(name: str, persona: str, expected) -> list[str]:
    """Every way the persona's Totals line disagrees with expected.yaml (empty = fine)."""
    match = TOTALS.search(persona)
    if not match:
        return [f"{name}: no Totals line"]
    found = []
    fees = sum(expected.fees_pkr.values(), Decimal(0))
    for clause in match["body"].split("; "):
        m = CLAUSE.match(clause)
        if not m:
            found.append(f"{name}: bad clause {clause!r}")
            continue
        food = _food(expected, m["order"])
        if food + fees != Decimal(m["figure"]):
            found.append(f"{name}: {clause!r} should be {food + fees}")
        minimum = MINIMUM_FOOD_PKR.get(name)
        if minimum is not None and (food < minimum) != bool(m["below"]):
            found.append(f"{name}: {clause!r} has the wrong below-the-minimum mark (food {food}, minimum {minimum})")
    return found


def _fixed_order(expectations) -> dict:
    """The fixed-order scenarios (a `wanted` list). Menu-mode ones add up from the menu instead of a Totals line,
    because the agent picks its own dishes: see tests/test_menu_scenarios.py."""
    from order_agent.model.brief import load_brief

    return {n: e for n, e in expectations.items() if not load_brief(Path(__file__).parent.parent / e.brief).menu_mode}


def test_every_persona_has_a_totals_line_and_every_figure_is_right():
    expectations = _fixed_order(load_expected())
    assert len(expectations) == 11
    for name, expected in expectations.items():
        assert problems(name, _persona(name), expected) == []


def test_check_catches_a_corrupted_figure_and_a_wrong_mark():
    expected = load_expected()
    persona = _persona("happy_path")
    assert "2 chicken biryani + 1 raita = 2100" in persona
    bad = persona.replace("2 chicken biryani + 1 raita = 2100", "2 chicken biryani + 1 raita = 1250")
    assert any("should be 2100" in p for p in problems("happy_path", bad, expected["happy_path"]))
    minimum = _persona("minimum_reachable")
    unmarked = minimum.replace(" (below the minimum)", "")
    assert any("below-the-minimum" in p for p in problems("minimum_reachable", unmarked, expected["minimum_reachable"]))
    assert problems("happy_path", "no totals here", expected["happy_path"]) == ["happy_path: no Totals line"]


def test_totals_cover_the_plausible_orders():
    """Single-dish and mixed orders the bot might plausibly place must be on the line (rule c depends on it)."""
    def orders(name):
        return {c.split(" = ")[0] for c in TOTALS.search(_persona(name))["body"].split("; ")}

    assert {"1 chicken biryani", "1 chicken biryani + 1 raita"} <= orders("happy_path")
    assert "1 chicken karahi + 1 chicken pulao" in orders("sold_out_substitute")
    assert {"1 raita", "1 prawn biryani", "1 prawn biryani + 1 raita"} <= orders("sold_out_no_substitute")


# Food subtotals (spec 005 follow-up): the simulator kept getting the food-only subtotal wrong in the minimum
# scenarios ("2 biryani + 2 raita = Rs 2200", really 2100; runs 20261128-235738, 20261129-160325), so those two
# personas also carry exact food subtotals. Optional marks: "(below the minimum)" / "(meets the minimum)", and
# ", total <n> with delivery" inside the mark.
FOOD = re.compile(
    r"Food subtotals \(Rs, before the delivery fee; the minimum applies to these\): (?P<body>.+?)\. When you state a food subtotal, use these exact figures; never add it up yourself\."
)
FOOD_CLAUSE = re.compile(r"^(?P<order>.+?) = (?P<figure>\d+)(?: \((?P<mark>below|meets) the minimum(?:, total (?P<total>\d+) with delivery)?\))?$")


def food_problems(name: str, persona: str, expected) -> list[str]:
    """Every way the persona's Food subtotals line disagrees with expected.yaml (empty = fine)."""
    match = FOOD.search(persona)
    if not match:
        return [f"{name}: no Food subtotals line"]
    found = []
    fees = sum(expected.fees_pkr.values(), Decimal(0))
    minimum = MINIMUM_FOOD_PKR[name]
    for clause in match["body"].split("; "):
        m = FOOD_CLAUSE.match(clause)
        if not m:
            found.append(f"{name}: bad clause {clause!r}")
            continue
        food = _food(expected, m["order"])
        if food != Decimal(m["figure"]):
            found.append(f"{name}: {clause!r} should be {food}")
        if m["mark"] and (m["mark"] == "below") != (food < minimum):
            found.append(f"{name}: {clause!r} has the wrong minimum mark (food {food}, minimum {minimum})")
        if m["total"] and Decimal(m["total"]) != food + fees:
            found.append(f"{name}: {clause!r} total should be {food + fees}")
    return found


def test_minimum_personas_carry_exact_food_subtotals():
    expectations = load_expected()
    found = [p for name in MINIMUM_FOOD_PKR for p in food_problems(name, _persona(name), expectations[name])]
    assert found == []


def test_food_checker_catches_the_simulators_mistake():
    expected = load_expected()["minimum_reachable"]
    persona = _persona("minimum_reachable").replace("2 chicken biryani + 2 raita = 2100", "2 chicken biryani + 2 raita = 2200")
    assert any("should be 2100" in p for p in food_problems("minimum_reachable", persona, expected))


# Audio runs 20261130-134155, -135702, -140214: the simulator added the delivery fee to a total that already includes
# it (Rs 2100 + 150 = "Rs 2250"), and once produced a stray "○" its TTS could not speak (20261130-134715).
NO_DOUBLE_FEE = "These totals already include the delivery fee: say them as they are and never add the delivery fee to them again."
PLAIN_WORDS = "Use plain words and digits only: no symbols, emoji or markdown."
ALL_SCENARIOS = sorted(p.stem for p in SCENARIO_DIR.glob("*.yaml"))


def test_every_persona_says_totals_already_include_delivery():
    missing = [name for name in _fixed_order(load_expected()) if NO_DOUBLE_FEE not in _persona(name)]
    assert missing == []


def test_every_persona_asks_for_plain_words_only():
    missing = [name for name in ALL_SCENARIOS if PLAIN_WORDS not in _persona(name)]
    assert missing == []


def test_totals_rows_never_exceed_the_brief_outside_the_minimum_scenarios():
    """Audio runs 20261130-143927 and -144333: for 2 biryani + 1 raita (Rs 2100) the simulator quoted the
    neighbouring "2 chicken biryani + 2 raita = 2250" row, an order the brief can never make (raita: 1, optional).
    Outside the two minimum scenarios (where extra raita is the point), a row may not order more of an item than
    the brief's line allows."""
    from order_agent.model.brief import load_brief
    from order_agent.model.matching import match_line

    expectations = _fixed_order(load_expected())
    found = []
    for name in expectations:
        if name in MINIMUM_FOOD_PKR:
            continue
        brief = load_brief(Path(__file__).parent.parent / expectations[name].brief)
        match = TOTALS.search(_persona(name))
        for clause in match["body"].split("; "):
            order = CLAUSE.match(clause)["order"]
            for term in order.split(" + "):
                m = TERM.match(term.strip())
                line = match_line(brief, m["name"])
                if line is not None and int(m["qty"]) > line[0].quantity:
                    found.append(f"{name}: {clause!r} orders {m['qty']} x {m['name']} (brief allows {line[0].quantity})")
    assert found == []
