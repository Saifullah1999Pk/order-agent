"""HeardMenu: which dishes are on the menu as heard (menu mode, Task 3).

Restaurant lines are speech-to-text: missing punctuation, filler words and prices in words are normal."""

from order_agent.model.planning import HeardMenu


def _menu(*lines: tuple[str, str]) -> HeardMenu:
    menu = HeardMenu()
    for who, text in lines:
        (menu.agent_said if who == "agent" else menu.restaurant_said)(text)
    return menu


def _not_offered(name: str) -> str:
    return f"'{name}' has not been offered by the restaurant. Ask what they have first."


def test_named_in_long_menu_line():
    menu = _menu(("restaurant",
                  "In BBQ we have chicken tikka boti nine hundred, seekh kabab eight hundred and fifty, malai boti one "
                  "thousand, reshmi kabab nine fifty, chicken wings seven hundred and garlic naan sixty rupees"))
    for name in ("chicken tikka boti", "seekh kabab", "malai boti", "reshmi kabab", "chicken wings", "garlic naan"):
        assert menu.check(name) is None, name


def test_long_menu_line_without_punctuation_uses_prices_as_boundaries():
    menu = _menu(("restaurant", "um we have chicken tikka boti 900 seekh kabab eight hundred naan 50 only"))
    for name in ("chicken tikka boti", "seekh kabab", "naan"):
        assert menu.check(name) is None, name


def test_category_is_not_an_item():
    menu = _menu(("restaurant", "we have BBQ"))
    assert menu.check("bbq platter") == _not_offered("bbq platter")


def test_shortened_name_refused():
    menu = _menu(("restaurant", "chicken tikka boti, seekh kabab and naan"))
    assert menu.check("chicken tikka") == "Use the name as the restaurant said it: 'chicken tikka boti'."
    assert menu.check("chicken tikka boti") is None


def test_leading_shortened_name_refused():
    menu = _menu(("restaurant", "In BBQ we have chicken tikka boti, seekh kabab and naan"))
    assert menu.check("tikka boti") == "Use the name as the restaurant said it: 'chicken tikka boti'."
    assert menu.check("kabab") == "Use the name as the restaurant said it: 'seekh kabab'."
    assert menu.check("chicken tikka boti") is None


def test_long_unpunctuated_line_does_not_refuse_full_names():
    menu = _menu(("restaurant", "we have chicken tikka boti seekh kabab naan raita"))
    assert menu.check("seekh kabab") is None
    assert menu.check("chicken tikka boti") is None
    assert menu.check("bbq platter") == _not_offered("bbq platter")


def test_name_followed_by_its_price_or_size_is_not_shortened():
    menu = _menu(("restaurant", "chicken karahi is nine hundred, mutton karahi full two thousand"))
    assert menu.check("chicken karahi") is None
    assert menu.check("mutton karahi") is None


def test_full_name_said_elsewhere_beats_a_shortened_occurrence():
    menu = _menu(("restaurant", "chicken tikka boti and chicken tikka"))
    assert menu.check("chicken tikka") is None


def test_affirmed_by_yes():
    menu = _menu(("agent", "Do you have chicken karahi?"), ("restaurant", "Yes, nine hundred"))
    assert menu.check("chicken karahi") is None


def test_affirmed_by_price_only():
    menu = _menu(("agent", "Do you have chicken karahi?"), ("restaurant", "900 rupees"))
    assert menu.check("chicken karahi") is None


def test_not_affirmed_when_sold_out():
    menu = _menu(("agent", "Do you have mutton karahi?"), ("restaurant", "Sorry, it's finished"))
    assert menu.check("mutton karahi") == _not_offered("mutton karahi")


def test_not_affirmed_when_the_answer_is_no_and_another_dish_is_priced():
    menu = _menu(("agent", "Do you have mutton karahi?"), ("restaurant", "No, we have chicken karahi for 900"))
    assert menu.check("mutton karahi") == _not_offered("mutton karahi")
    assert menu.check("chicken karahi") is None


def test_ji_nahi_is_a_no():
    menu = _menu(("agent", "Do you have mutton karahi?"), ("restaurant", "ji nahi, sirf chicken karahi 900"))
    assert menu.check("mutton karahi") == _not_offered("mutton karahi")


def test_yes_with_a_longer_name_asks_for_that_name():
    menu = _menu(("agent", "Do you have chicken tikka?"), ("restaurant", "Yes, chicken tikka boti, nine hundred"))
    assert menu.check("chicken tikka") == "Use the name as the restaurant said it: 'chicken tikka boti'."


def test_a_small_number_is_not_a_price():
    menu = _menu(("agent", "Do you have chicken karahi?"), ("restaurant", "one minute please"))
    assert menu.check("chicken karahi") == _not_offered("chicken karahi")


def test_affirmation_only_counts_for_the_next_line():
    menu = _menu(("agent", "Do you have chicken karahi?"), ("restaurant", "Let me check."),
                 ("restaurant", "Yes, nine hundred"))
    assert menu.check("chicken karahi") == _not_offered("chicken karahi")


def test_affirmation_after_filler():
    menu = _menu(("agent", "And do you have raita?"), ("restaurant", "um haan ji"))
    assert menu.check("raita") is None


def test_agent_naming_a_dish_alone_is_not_enough():
    menu = _menu(("agent", "Do you have chicken karahi?"))
    assert menu.check("chicken karahi") == _not_offered("chicken karahi")


def test_plural_and_case_tolerated():
    menu = _menu(("restaurant", "We have Naans and raita"))
    assert menu.check("naan") is None
