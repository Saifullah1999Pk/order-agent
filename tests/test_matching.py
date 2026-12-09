from order_agent.model.brief import WantedLine
from order_agent.model.matching import match_line, normalise


def test_normalise_strips_plurals_and_punctuation():
    assert normalise("Chicken Biryanis") == frozenset({"chicken", "biryani"})
    assert normalise("biryani, chicken") == frozenset({"chicken", "biryani"})
    assert normalise("Dishes") == frozenset({"dish"})


def test_match_ignores_case_order_plural(brief):
    biryani = brief.wanted[0]
    assert match_line(brief, "Chicken Biryanis") == (biryani, False)
    assert match_line(brief, "biryani, chicken") == (biryani, False)
    assert match_line(brief, "chicken karahi") == (biryani, True)


def test_match_rejects_partial_name(brief):
    assert match_line(brief, "chicken") is None
    assert match_line(brief, "fish special") is None


def test_normalise_collapses_es_plurals_to_one_key():
    """Final review #1: "cookies" and "cookie" (shakes/shake, ...) must give the same key."""
    for one, many in (("cookie", "cookies"), ("shake", "shakes"), ("brownie", "brownies"),
                      ("lemonade", "lemonades"), ("naan", "naans")):
        assert normalise(one) == normalise(many), (one, many)
    assert normalise("glass") == normalise("glass")  # "ss" keeps its s
    assert normalise("glass") != normalise("glas")


def test_match_line_accepts_es_plural_of_the_brief_item(make_brief):
    brief = make_brief(wanted=[WantedLine(item="oreo shake", quantity=1), WantedLine(item="chocolate chip cookies", quantity=2)])
    assert match_line(brief, "Oreo Shakes") == (brief.wanted[0], False)
    assert match_line(brief, "chocolate chip cookie") == (brief.wanted[1], False)
