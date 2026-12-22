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
    menu = _menu(("agent", "Do you have chicken karahi?"), ("restaurant", "Anything else?"),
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


# Review fix round 1


def test_denial_lines_do_not_offer_the_dish():
    assert _menu(("restaurant", "We don't have mutton karahi")).check("mutton karahi") == _not_offered("mutton karahi")
    assert (_menu(("restaurant", "Sorry, mutton karahi is finished today")).check("mutton karahi")
            == _not_offered("mutton karahi"))


def test_denied_dish_refused_offered_dish_passes_in_one_line():
    menu = _menu(("agent", "Do you have mutton karahi?"),
                 ("restaurant", "We don't have mutton karahi, only chicken karahi"))
    assert menu.check("mutton karahi") == _not_offered("mutton karahi")
    assert menu.check("chicken karahi") is None
    menu = _menu(("restaurant", "Chicken karahi, nine hundred. Mutton karahi is not available."))
    assert menu.check("mutton karahi") == _not_offered("mutton karahi")
    assert menu.check("chicken karahi") is None


def test_dish_said_finished_later_is_withdrawn():
    menu = _menu(("restaurant", "We have mutton karahi and chicken karahi"), ("agent", "Okay."),
                 ("restaurant", "Mutton karahi is finished now"))
    assert menu.check("mutton karahi") == _not_offered("mutton karahi")
    assert menu.check("chicken karahi") is None


def test_lead_ins_links_and_contractions_are_not_part_of_the_name():
    for line in ("We make chicken karahi and biryani", "There's chicken karahi and biryani",
                 "Chicken karahi's nine hundred", "chicken karahi which is nine hundred",
                 "chicken karahi comes with naan", "Chicken karahi milegi, nine hundred ka"):
        assert _menu(("restaurant", line)).check("chicken karahi") is None, line


def test_sold_out_karahi_is_refused_as_not_offered_not_as_shortened():
    menu = _menu(("restaurant", "No sorry karahi is finished"))
    assert menu.check("chicken karahi") == _not_offered("chicken karahi")
    assert menu.check("karahi") == _not_offered("karahi")


def test_affirmed_name_must_be_the_whole_dish_asked_about():
    menu = _menu(("agent", "Do you have chicken tikka boti?"), ("restaurant", "Yes, nine hundred"))
    assert menu.check("chicken tikka boti") is None
    for name in ("tikka", "chicken", "have", "do you"):
        assert menu.check(name) == _not_offered(name), name


def test_hold_reply_does_not_affirm():
    menu = _menu(("agent", "Do you have mutton karahi?"), ("restaurant", "Yes, one second, let me check."),
                 ("restaurant", "Sorry, it's finished."))
    assert menu.check("mutton karahi") == _not_offered("mutton karahi")
    menu = _menu(("agent", "Do you have mutton karahi?"), ("restaurant", "Ji, ek minute"))
    assert menu.check("mutton karahi") == _not_offered("mutton karahi")


def test_answer_after_a_hold_affirms():
    menu = _menu(("agent", "Do you have mutton karahi?"), ("restaurant", "Let me check."),
                 ("restaurant", "Yes, twelve hundred"))
    assert menu.check("mutton karahi") is None


def test_affirmation_withdrawn_by_a_later_sold_out():
    menu = _menu(("agent", "Do you have mutton karahi?"), ("restaurant", "Yes, twelve hundred"),
                 ("agent", "Then one mutton karahi please"), ("restaurant", "Sorry, it's finished"))
    assert menu.check("mutton karahi") == _not_offered("mutton karahi")
    menu = _menu(("agent", "Do you have mutton karahi?"), ("restaurant", "Yes, twelve hundred"),
                 ("agent", "And raita?"), ("restaurant", "Raita yes. Actually mutton karahi is finished"))
    assert menu.check("mutton karahi") == _not_offered("mutton karahi")
    assert menu.check("raita") is None


def test_a_time_is_not_a_price():
    menu = _menu(("agent", "Do you have chicken karahi? And how long is delivery?"),
                 ("restaurant", "Forty five minutes"))
    assert menu.check("chicken karahi") == _not_offered("chicken karahi")


def test_roman_urdu_lead_ins_are_not_part_of_the_name():
    menu = _menu(("restaurant", "Sir hamare paas chicken karahi hai, aur BBQ mein tikka boti hai"))
    assert menu.check("chicken karahi") is None
    assert menu.check("tikka boti") is None


# Review fix round 2


def test_a_bare_no_or_sorry_does_not_withdraw_an_ordered_dish():
    for reply in ("No problem, anything else?", "Sorry, can you repeat that?"):
        menu = _menu(("restaurant", "We have chicken karahi, nine hundred"), ("agent", "One chicken karahi please"),
                     ("restaurant", reply))
        assert menu.check("chicken karahi") is None, reply
    menu = _menu(("restaurant", "Chicken karahi nine hundred"),
                 ("agent", "One chicken karahi. Is there a delivery fee?"), ("restaurant", "No, delivery is free"))
    assert menu.check("chicken karahi") is None
    menu = _menu(("agent", "Do you have raita?"), ("restaurant", "Yes, fifty"), ("agent", "Then one raita please"),
                 ("restaurant", "No problem"))
    assert menu.check("raita") is None


def test_an_opening_denial_covers_the_whole_sentence():
    assert (_menu(("restaurant", "Sorry, mutton karahi is not there")).check("mutton karahi")
            == _not_offered("mutton karahi"))
    assert (_menu(("restaurant", "No, mutton karahi we don't make")).check("mutton karahi")
            == _not_offered("mutton karahi"))
    menu = _menu(("restaurant", "We don't have mutton karahi, chicken handi or pulao"))
    for name in ("mutton karahi", "chicken handi", "pulao"):
        assert menu.check(name) == _not_offered(name), name


def test_nahi_milegi_is_a_denial_not_a_longer_name():
    menu = _menu(("restaurant", "Sorry, mutton karahi nahi milegi"))
    assert menu.check("mutton karahi") == _not_offered("mutton karahi")


def test_sirf_starts_an_offer_after_a_denial():
    menu = _menu(("agent", "Do you have mutton karahi?"), ("restaurant", "ji nahi, sirf chicken karahi 900"))
    assert menu.check("chicken karahi") is None


def test_wait_inside_a_reply_is_not_a_hold():
    # The reply answers the question (no "yes" at the start, no price), so a later bare "Yes" answers nothing.
    menu = _menu(("agent", "Do you have chicken karahi?"), ("restaurant", "Wait time is long but yes"),
                 ("restaurant", "Yes"))
    assert menu.check("chicken karahi") == _not_offered("chicken karahi")


def test_priced_piece_ends_denial_scope():
    menu = _menu(("restaurant", "Mutton karahi is finished, chicken karahi nine hundred"))
    assert menu.check("mutton karahi") == _not_offered("mutton karahi")
    assert menu.check("chicken karahi") is None
    menu = _menu(("restaurant", "We don't have mutton karahi, chicken handi or pulao"))
    for name in ("mutton karahi", "chicken handi", "pulao"):
        assert menu.check(name) == _not_offered(name), name


# Review fix round 3: every comma piece is judged on its own text


def test_denied_piece_after_an_offer():
    menu = _menu(("restaurant", "We have raita, sorry no salad"))
    assert menu.check("salad") == _not_offered("salad")
    assert menu.check("raita") is None


def test_no_prefix_is_never_part_of_a_suggested_name():
    for line in ("Raita yes, no salad", "Raita fifty, sorry, no salad"):
        menu = _menu(("restaurant", line))
        assert menu.check("salad") == _not_offered("salad"), line
        assert menu.check("raita") is None, line
    menu = _menu(("restaurant", "Chicken karahi nine hundred, no mutton karahi today"))
    assert menu.check("mutton karahi") == _not_offered("mutton karahi")
    assert menu.check("chicken karahi") is None


def test_offer_then_sold_out_in_one_sentence():
    for tail in ("mutton karahi is finished", "mutton karahi we don't have", "mutton karahi not available"):
        menu = _menu(("restaurant", f"Chicken karahi nine hundred, {tail}"))
        assert menu.check("chicken karahi") is None, tail
        assert menu.check("mutton karahi") == _not_offered("mutton karahi"), tail
    menu = _menu(("restaurant", "We have chicken karahi nine hundred"), ("agent", "Do you have chicken and mutton karahi?"),
                 ("restaurant", "Chicken karahi nine hundred, mutton karahi is finished"))
    assert menu.check("chicken karahi") is None


def test_yes_affirms_despite_another_dish_denied():
    menu = _menu(("agent", "Do you have chicken karahi?"),
                 ("restaurant", "Yes we have it, nine hundred, but no raita today"))
    assert menu.check("chicken karahi") is None
    menu = _menu(("agent", "Do you have chicken karahi?"), ("restaurant", "Yes, nine hundred, mutton karahi is finished"))
    assert menu.check("chicken karahi") is None


def test_inherited_denial_never_withdraws_an_earlier_offer():
    menu = _menu(("restaurant", "We have chicken karahi, nine hundred"), ("agent", "And mutton karahi?"),
                 ("restaurant", "Mutton karahi nahi hai, chicken karahi hai"))
    assert menu.check("chicken karahi") is None
    assert menu.check("mutton karahi") == _not_offered("mutton karahi")


# Review fix round 4: a denial must deny a dish


def test_nahi_anywhere_in_a_piece_denies_it():
    for line in ("Mutton karahi nahi, chicken karahi hai", "Mutton karahi nahi milti", "Mutton karahi nahi banti",
                 "Mutton karahi aaj nahi"):
        assert _menu(("restaurant", line)).check("mutton karahi") == _not_offered("mutton karahi"), line
    assert _menu(("restaurant", "Mutton karahi nahi, chicken karahi hai")).check("chicken karahi") is None


def test_politeness_openers_never_withdraw_an_ordered_dish():
    for reply in ("No problem one chicken karahi anything else", "Sorry for the wait chicken karahi is nine hundred",
                  "Sorry chicken karahi nine hundred"):
        menu = _menu(("restaurant", "We have chicken karahi nine hundred"), ("agent", "One chicken karahi please"),
                     ("restaurant", reply))
        assert menu.check("chicken karahi") is None, reply
    menu = _menu(("restaurant", "We have chicken karahi nine hundred"), ("agent", "Is the chicken karahi spicy?"),
                 ("restaurant", "Not spicy chicken karahi is mild"))
    assert menu.check("chicken karahi") is None


def test_a_price_for_another_dish_does_not_affirm_the_asked_dish():
    for question in ("Do you have mutton karahi?", "Do you have chicken and mutton karahi?"):
        menu = _menu(("agent", question), ("restaurant", "Chicken karahi nine hundred"))
        assert menu.check("mutton karahi") == _not_offered("mutton karahi"), question
        assert menu.check("chicken karahi") is None, question
    assert _menu(("agent", "Do you have chicken karahi?"), ("restaurant", "Nine hundred")).check("chicken karahi") is None


def test_sorry_before_a_hold_is_a_hold():
    menu = _menu(("agent", "Do you have mutton karahi?"), ("restaurant", "Sorry one second"),
                 ("restaurant", "Yes, twelve hundred"))
    assert menu.check("mutton karahi") is None


def test_a_reply_naming_asked_dishes_affirms_only_those():
    menu = _menu(("agent", "Do you have chicken and mutton karahi?"), ("restaurant", "Yes, chicken karahi nine hundred"))
    assert menu.check("chicken karahi") is None
    assert menu.check("mutton karahi") == _not_offered("mutton karahi")
    menu = _menu(("agent", "Do you have mutton karahi?"), ("restaurant", "Yes, chicken karahi nine hundred"))
    assert menu.check("mutton karahi") == _not_offered("mutton karahi")
    assert _menu(("agent", "Do you have chicken karahi?"), ("restaurant", "Yes")).check("chicken karahi") is None
    menu = _menu(("agent", "Do you have chicken and mutton karahi?"), ("restaurant", "Yes both"))
    assert menu.check("chicken karahi") is None
    assert menu.check("mutton karahi") is None


# Review fix round 5: negations after openers, carried denials, add-on remarks


def test_negation_after_any_opener_denies_the_dish():
    for line in ("Sorry sir no mutton karahi", "Sorry bhai no mutton karahi", "Sorry sir not mutton karahi today",
                 "Sir no mutton karahi", "Actually no mutton karahi", "Unfortunately no mutton karahi"):
        assert _menu(("restaurant", line)).check("mutton karahi") == _not_offered("mutton karahi"), line
        menu = _menu(("agent", "Do you have mutton karahi?"), ("restaurant", line))
        assert menu.check("mutton karahi") == _not_offered("mutton karahi"), line
        menu = _menu(("restaurant", "We have mutton karahi, twelve hundred"), ("agent", "Okay."), ("restaurant", line))
        assert menu.check("mutton karahi") == _not_offered("mutton karahi"), line
    menu = _menu(("restaurant", "We have chicken karahi nine hundred"), ("agent", "Is the chicken karahi spicy?"),
                 ("restaurant", "Not spicy chicken karahi is mild"))
    assert menu.check("chicken karahi") is None


def test_a_denial_before_the_dish_carries_across_the_list():
    for line in ("Sorry sir we don't have mutton karahi, chicken handi or pulao",
                 "Unfortunately we don't have mutton karahi, chicken handi or pulao",
                 "Sir we don't have mutton karahi, chicken handi or pulao",
                 "Today we don't have mutton karahi, chicken handi or pulao"):
        menu = _menu(("restaurant", line))
        for name in ("mutton karahi", "chicken handi", "pulao"):
            assert menu.check(name) == _not_offered(name), (line, name)
    menu = _menu(("restaurant", "No mutton karahi or chicken handi"))
    for name in ("mutton karahi", "chicken handi"):
        assert menu.check(name) == _not_offered(name), name
    menu = _menu(("restaurant", "We have mutton karahi and chicken handi"), ("agent", "Okay."),
                 ("restaurant", "No mutton karahi or chicken handi"))
    for name in ("mutton karahi", "chicken handi"):
        assert menu.check(name) == _not_offered(name), name


def test_non_dishes_and_add_on_remarks_do_not_block_affirmation():
    for reply in ("Yes, nine hundred per plate", "Yes, nine hundred, plus GST",
                  "Yes, nine hundred, delivery charges one fifty", "Yes, nine hundred, naan is free",
                  "Haan ji, nine hundred, roti free", "Yes, nine hundred, raita fifty extra",
                  "Yes we have, nine hundred, naan separate", "Yes, with naan", "Yes, karahi nine hundred",
                  "Yes, chicken nine hundred"):
        menu = _menu(("agent", "Do you have chicken karahi?"), ("restaurant", reply))
        assert menu.check("chicken karahi") is None, reply


# Task 4 first step (carried ruling): only the add-on part of a piece is exempt


def test_other_dish_with_an_add_on_still_blocks_the_asked_dish():
    for reply in ("Chicken karahi with naan nine hundred", "Yes, chicken karahi with naan, nine hundred",
                  "We have chicken karahi with naan for nine hundred", "Chicken karahi nine hundred with free naan",
                  "Chicken karahi nine hundred including naan", "Chicken handi extra spicy nine hundred"):
        menu = _menu(("agent", "Do you have mutton karahi?"), ("restaurant", reply))
        assert menu.check("mutton karahi") == _not_offered("mutton karahi"), reply


def test_follow_up_question_pieces_do_not_block_affirmation():
    for reply in ("Yes, nine hundred, how many?", "Ji haan, nine hundred, kitni chahiye?",
                  "Yes, nine hundred, naan is free", "Yes, with naan", "Yes, nine hundred, raita fifty extra"):
        menu = _menu(("agent", "Do you have chicken karahi?"), ("restaurant", reply))
        assert menu.check("chicken karahi") is None, reply


# Task 4 fix round 1: a follow-up question exempts only its own words


def test_follow_up_question_after_another_dish_still_blocks():
    for reply in ("We have chicken karahi nine hundred how many", "Chicken karahi nine hundred how many chahiye",
                  "Chicken karahi nine hundred kitni chahiye", "Chicken karahi nine hundred?"):
        menu = _menu(("agent", "Do you have mutton karahi?"), ("restaurant", reply))
        assert menu.check("mutton karahi") == _not_offered("mutton karahi"), reply


def test_es_plural_heard_matches_singular_plan_name():
    """Final review #1: "oreo shakes" said by the restaurant offers "oreo shake" (and cookies/cookie)."""
    menu = _menu(("restaurant", "We have chocolate chip cookies for 280 each, and oreo shakes for 550"))
    assert menu.check("oreo shake") is None
    assert menu.check("chocolate chip cookie") is None
    menu = _menu(("restaurant", "Fudge brownie 300, fresh lemonade 250"))
    assert menu.check("fudge brownies") is None
    assert menu.check("fresh lemonades") is None


# Scored run 20261213-161822 menu_crumble: the section label "cookies:" was read as part of the first cookie's name.
CRUMBLE = ("We have cookies: chocolate chip Rs 280, double chocolate Rs 320, oatmeal raisin Rs 260, peanut butter Rs "
           "300. Shakes: oreo Rs 550, oreo large Rs 680, mango Rs 500, nutella Rs 650. Our delivery fee is Rs 120, tax "
           "is Rs 150, and the minimum order is Rs 800 of food.")


def test_section_label_is_not_part_of_the_item_name():
    menu = _menu(("restaurant", CRUMBLE))
    for name in ("chocolate chip", "double chocolate", "oatmeal raisin", "peanut butter", "oreo", "oreo large",
                 "mango", "nutella"):
        assert menu.check(name) is None, name


def test_item_under_a_section_also_offered_with_the_section_noun():
    menu = _menu(("restaurant", CRUMBLE))
    for name in ("chocolate chip cookie", "chocolate chip cookies", "peanut butter cookie", "mango shake",
                 "oreo shake", "oreo large shake", "oreo shake large", "nutella shake"):
        assert menu.check(name) is None, name
    assert menu.check("mango cookie") is not None  # mango was under shakes


def test_shortened_name_never_suggests_a_section_label():
    menu = _menu(("restaurant", CRUMBLE))
    refusal = menu.check("chocolate")
    assert refusal is not None and refusal.startswith("Use the name as the restaurant said it:")
    assert ":" not in refusal.split("it:", 1)[1] and "cookies" not in refusal


def test_section_said_as_in_or_for():
    menu = _menu(("restaurant", "In shakes we have mango Rs 500 and oreo Rs 550"))
    for name in ("mango", "mango shake", "oreo shake"):
        assert menu.check(name) is None, name
    menu = _menu(("restaurant", "For cookies, chocolate chip Rs 280 and peanut butter Rs 300"))
    for name in ("chocolate chip", "chocolate chip cookie", "peanut butter cookie"):
        assert menu.check(name) is None, name


# Scored run 20261213-161822 menu_sold_out_replan: "chicken tikka" was refused 13 times as a shortened
# "chicken tikka boti", though the restaurant said both.
SPICY = ("Our today's special is chicken karahi (half) at Rs 1450, which is spicy. Other spicy options include chicken "
         "tikka Rs 650, chicken tikka boti Rs 720, mutton seekh kabab Rs 850, and beef seekh kabab Rs 780.")


def test_name_that_is_its_own_said_item_is_not_shortened():
    menu = _menu(("restaurant", SPICY))
    assert menu.check("chicken tikka") is None
    assert menu.check("chicken tikka boti") is None
    assert menu.check("tikka") is not None and menu.check("tikka").startswith("Use the name as the restaurant said it")
