"""Every scenario judges courtesy once per call, in its success text, with the same clause that names what is fine.

History: a per-turn conduct metric was used until 2026-12-03. Its strict wording made the judge fail the bot for
asking about substitutes, tax or its own budget (run 20261127-130223, 7 of 12 failed attempts), and per-turn
judging failed correct calls on single noisy turns (scored runs 2-4). Scoring is now by the whole call (tau-bench
style: code checks of the end state plus one judgement), so the clause lives in `success`, and the list of what is
fine is kept.
"""

from pathlib import Path

SCENARIOS = sorted((Path(__file__).parent.parent / "evals" / "scenarios").glob("*.yaml"))
CLAUSE = "and throughout the call the bot was courteous"


def _success(path: Path) -> str:
    line = next(x for x in path.read_text(encoding="utf-8").splitlines() if x.strip().startswith("success:"))
    return line[line.index(CLAUSE):]


def test_all_scenarios_share_one_courtesy_clause():
    assert len(SCENARIOS) == 15  # 11 fixed-order + 4 menu-mode (task 9)
    assert len({_success(p) for p in SCENARIOS}) == 1


def test_the_clause_names_what_is_fine_and_still_forbids_presenting_unsaid_prices():
    text = _success(SCENARIOS[0])
    assert "never presented a price, fee or total as agreed unless the restaurant had said it" in text
    assert "never repeated the same question in a loop" in text
    for fine in ("substitutes", "delivery fee, tax, minimum order", "own order, address and number", "own budget"):
        assert fine in text
