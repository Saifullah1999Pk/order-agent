"""Rupee prices Whisper writes as dollars (live calls 20261214-073542 and 073703): "$6.50" is 650 rupees."""

from types import SimpleNamespace

import pytest
from loguru import logger
from pipecat.frames.frames import TranscriptionFrame
from pipecat.services.whisper.stt import WhisperSTTService

from order_agent.heads.livekit.local_stt import WhisperSTT
from order_agent.heads.shared.hearing import as_rupees
from order_agent.heads.voice.fast_stt import HedgedWhisperSTTService, LocalWhisperSTTService
from order_agent.model.spoken_numbers import amounts_in
from test_livekit_local_stt import FakeWhisper, _heard

LINE_073542 = "For items we have chicken tikka for $6.50, malai boti for $7.90 and half chicken karahi for $14.50."
READ_073542 = "For items we have chicken tikka for 650, malai boti for 790 and half chicken karahi for 1450."


@pytest.mark.parametrize(("heard", "read"), [
    (LINE_073542, READ_073542),
    ("Okay, the total is 18.40.", "Okay, the total is 1840."),  # 073703
    ("$2500, $2500.", "2500, 2500."),  # 073014
    ("Sure, we can do that. The total is $2490.", "Sure, we can do that. The total is 2490."),  # 073228
    ("Sorry, it's $2,390.", "Sorry, it's 2,390."),  # 073228
    ("Rs. 6.50 each", "Rs. 650 each"),
    ("Rs.7.90", "Rs.790"),
    ("malai boti is at 7.90", "malai boti is at 790"),
    ("The delivery fee is 1.50, tax 2.50", "The delivery fee is 150, tax 250"),
    ("$6.50-$7.90", "650-790"),
    # review round 2, M2: ".00" is the plain amount, as people do not say "twelve zero zero"
    ("It's 12.00 rupees", "It's 12 rupees"), ("Raita is $50.00 and naan $15.00.", "Raita is 50 and naan 15."),
    ("The delivery fee is $6.00", "The delivery fee is 6"),
    # M1: money near a word that is also used for times
    ("It comes to 18.40.", "It comes to 1840."), ("The total comes at 18.40", "The total comes at 1840"),
    ("It comes to about 18.40 in all.", "It comes to about 1840 in all."),
    ("There is a delivery fee of 1.50", "There is a delivery fee of 150"),
    ("We deliver for 1.50", "We deliver for 150"), ("Tikka is from 6.50 to 9.50", "Tikka is from 650 to 950"),
    ("The total is 18.40 by the way", "The total is 1840 by the way"), ("Here it is, 7.90", "Here it is, 790"),
    ("It will be ready at 10.30, the total is 18.40.", "It will be ready at 10.30, the total is 1840."),
    ("We close at 10.30 and the tikka is 6.50", "We close at 10.30 and the tikka is 650"),
    ("At this time it is $10.30", "At this time it is 1030"),
])
def test_an_amount_with_two_decimals_is_the_joined_rupee_amount(heard, read):
    assert as_rupees(heard) == read


@pytest.mark.parametrize("line", [
    "We close at 10.30 pm.", "It will reach you by 8.15.", "We are open until 11.30", "Delivered at 9.45 tonight",
    "It's 10.30 p.m. now", "The kitchen closes at 10.30.", "at 7.30 o'clock",
    "We are open from 10.30 to 11.30.", "Open 10.30 to 11.30", "It's 10.30 to 11.30 pm", "The time is 8.30.",
    "The time is now 8.30", "Delivery by around 8.45.", "It'll be there 8.30", "It will be there around 9.15.",
    "deliver at 10.30", "We can deliver it to you at 10.30", "Your rider arrives 9.45", "It will reach at 9.15.",
    "It will reach you between 8.30 and 9.15", "We can deliver it to you by 10.30.", "after about 9.30",
    "GST is 16.50%", "There is 12.50 percent tax", "5.25 per cent",
    "A 1.5 litre bottle is 200 rupees", "The 2.25 litre bottle", "1.25 kg", "1.50 hours",
    "Call 0300.12.34567", "My number is 0300-1234567", "Version 1.50.20", "1,450.50", "2490.00", "0.50",
    "The total is 2490", "1.5 lakh", "2.50 lakh", "45 minutes.", "House 12, Street 4, F-7/2",
])
def test_times_percentages_litres_and_phone_numbers_stay(line):
    assert as_rupees(line) == line


async def test_livekit_head_hears_rupees():
    stt = WhisperSTT(model=FakeWhisper(" " + LINE_073542))
    heard = await _heard(stt)
    assert heard == READ_073542
    assert {650, 790, 1450} <= amounts_in(heard)


@pytest.mark.parametrize("cls", [LocalWhisperSTTService])
async def test_pipecat_head_hears_rupees(cls, monkeypatch):
    async def run_stt(self, audio):
        yield TranscriptionFrame("Okay, the total is 18.40.", "user", "now")

    monkeypatch.setattr(WhisperSTTService, "run_stt", run_stt)
    service = object.__new__(cls)
    service._hint, service._menu = "Restaurant order: raita.", True
    assert [f.text async for f in service.run_stt(b"")] == ["Okay, the total is 1840."]


async def test_pipecat_groq_path_hears_rupees(monkeypatch):
    async def nothing(*_args):
        pass

    async def answer(_audio):
        return "Chicken tikka is $6.50"

    service = object.__new__(HedgedWhisperSTTService)
    service._hedge_after, service._user_id, service._settings = 1.0, "user", SimpleNamespace(language="en")
    for name in ("start_processing_metrics", "stop_processing_metrics", "_handle_transcription"):
        monkeypatch.setattr(service, name, nothing, raising=False)
    service._groq_text = service._local_text = answer
    assert [f.text async for f in service.run_stt(b"")] == ["Chicken tikka is 650"]


def test_073542_the_plan_is_made_with_the_prices_that_were_said():
    """The agent planned 6.5 and 14.5, was refused for the minimum, and gave up."""
    from decimal import Decimal

    from order_agent.model.planning import PlanLine
    from test_played_facts import menu_job

    s = menu_job().session
    s.hear(as_rupees("The delivery fee is 150, the tax is 250, the minimum is 1000 rupees."))
    s.hear(as_rupees(LINE_073542))
    assert s.set_fees(Decimal(150), Decimal(250)).ok and s.set_minimum_order(Decimal(1000)).ok
    assert s.plan_order([PlanLine("half chicken karahi", 1, Decimal(1450)), PlanLine("chicken tikka", 1, Decimal(650))]).ok
    # 073703: the total was refused as "has not said 1840"
    s.hear(as_rupees("Okay, the total is 18.40."))
    assert "has not said 1840" not in s.confirm_order(Decimal(1840), 45).message


def test_every_rewrite_is_logged():
    lines = []
    sink = logger.add(lambda m: lines.append(m.record["message"]), level="INFO")
    try:
        as_rupees("It is $6.50.")
        as_rupees("It is 650 rupees, by 8.30.")  # nothing changed
    finally:
        logger.remove(sink)
    (line,) = lines
    assert "It is $6.50." in line and "It is 650." in line
