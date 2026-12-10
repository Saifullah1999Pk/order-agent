"""The voice speaks a sentence clause by clause, so the first audio comes sooner (2026-12-03).

Measured with Kokoro on this PC's CPU: the address line's first audio took 4.1 s as one sentence and 0.7 s from its
first clause; the order line 2.2 s vs 1.3 s; the fee question 1.6 s vs 0.8 s. The speech filter, the goodbye-line
detection and the transcript still see whole sentences: only the synthesis is split.
"""

import asyncio
import inspect

from order_agent.heads.voice.clause_tts import ClauseKokoroTTSService, split_clauses


def test_a_sentence_is_split_at_commas_with_a_short_first_piece():
    assert split_clauses("My delivery address is House 12, Street 4, F-7/2, Islamabad, and my callback number is 0300 000 0000.") == [
        "My delivery address is House 12,",
        "Street 4, F-7/2,",
        "Islamabad, and my callback number is 0300 000 0000.",
    ]


def test_tiny_middle_pieces_join_the_next_one():
    pieces = split_clauses("Two chicken biryani, one raita, less spicy, and that's for delivery, please.")
    assert pieces[0] == "Two chicken biryani,"
    assert all(len(p.split()) >= 3 for p in pieces[1:-1])
    assert " ".join(pieces) == "Two chicken biryani, one raita, less spicy, and that's for delivery, please."


def test_a_sentence_without_commas_stays_whole():
    assert split_clauses("Is there a delivery fee?") == ["Is there a delivery fee?"]


def test_the_closing_line_still_reads_as_written():
    text = "Yes, please go ahead with the order. Thank you, goodbye."
    assert " ".join(split_clauses(text)) == text


def test_empty_text_gives_nothing():
    assert split_clauses("   ") == []


def test_each_piece_is_synthesised_in_turn():
    """run_tts hands the pieces to Kokoro one by one, in order."""
    seen = []

    class Fake(ClauseKokoroTTSService):
        def __init__(self):  # no model needed for this check
            pass

        async def _synthesise(self, text, context_id):
            seen.append(text)
            yield text

    async def collect():
        return [f async for f in Fake().run_tts("My delivery address is House 12, Street 4, F-7/2, Islamabad.", "ctx")]

    out = asyncio.run(collect())
    assert seen == ["My delivery address is House 12,", "Street 4, F-7/2, Islamabad."] and out == seen


def test_the_pipeline_uses_the_clause_voice():
    from order_agent.heads.voice import pipeline

    assert "ClauseKokoroTTSService(" in inspect.getsource(pipeline.run_call)
