"""LiveKit: a reply to an earlier line waits while Whisper is still busy with the caller's next one (all five live
calls of 2026-12-14: replies cut to "What", "Could", "Is", and tools run on half of what the caller said)."""

import asyncio
import time

from livekit_audio_fakes import VoiceCall
from livekit_fakes import FakeJob, call, text, written_reports
from order_agent.heads.livekit.hold import CallerSpeech, ReplyHold


def _requests(c) -> list[list[str]]:
    """The caller lines each LLM request saw."""
    return [[i.text_content for i in ctx.items if i.type == "message" and i.role == "user"] for ctx, _ in c.llm.requests]


async def test_073542_the_second_line_is_heard_before_the_agent_answers(tmp_path, monkeypatch):
    """"The delivery fee is 150 ..." was committed while "For items we have ..." was still being recognised: the agent
    recorded the fees, said "What" and was cut off. Now one reply answers both lines."""
    written_reports(monkeypatch)
    first = "The delivery fee is 150, the tax is 250, the minimum is 1000 rupees."
    second = "For items we have chicken tikka for 650, malai boti for 790 and half chicken karahi for 1450."
    job = FakeJob()
    async with VoiceCall(job, tmp_path, whisper=[(first, 0.05), (second, 1.0)],
                         llm=[(0.3, [call("set_price", {"price": 150})]), (0.1, [text("Tikka and karahi, please.")]),
                              (0, [text("Tikka and karahi, please.")])]) as c:
        await c.caller.say(0.2)
        await c.until(lambda: ("restaurant", first) in c.lines())
        await c.caller.say(0.15)  # at once: the reply to the first line is still being generated
        await c.until(lambda: ("restaurant", second) in c.lines())
        assert job.calls == [] and c.speaker.heard == []  # neither a tool call nor a word on half of it
        await c.until(lambda: c.speaker.heard)
        assert c.speaker.heard == ["Tikka and karahi, please."]
        assert _requests(c)[-1] == [first, second]


async def test_073014_a_tool_call_waits_for_the_caller_who_is_still_speaking(tmp_path, monkeypatch):
    """"The delivery time is..." / "45 minutes.": the reply was generated while the caller was speaking again."""
    written_reports(monkeypatch)
    job = FakeJob()
    async with VoiceCall(job, tmp_path, whisper=[("The delivery time is...", 0.05), ("45 minutes.", 0.4)],
                         llm=[(0.1, [call("set_price", {"price": 20})]), (0, [call("set_price", {"price": 45}, "c2")]),
                              (0, [text("Thank you.")])]) as c:
        await c.caller.say(0.2)
        await c.until(lambda: c.lines())
        await c.caller.say(0.5)
        await c.until(lambda: c.speaker.heard)
        assert job.calls == [("set_price", {"price": 45})]


async def test_an_empty_transcript_lets_the_held_reply_go_on(tmp_path, monkeypatch):
    written_reports(monkeypatch)
    job = FakeJob()
    async with VoiceCall(job, tmp_path, whisper=[("It is 650.", 0.05), ("", 0.6)],
                         llm=[(0.3, [text("Noted, thank you.")])]) as c:
        await c.caller.say(0.2)
        await c.until(lambda: c.lines())
        await c.caller.say(0.06)  # a cough
        coughed = time.monotonic()
        await c.until(lambda: c.speaker.heard)
        assert c.speaker.started_at[0] - coughed >= 0.6
        assert c.speaker.heard == ["Noted, thank you."] and len(c.llm.requests) == 1


async def test_nothing_is_held_when_nothing_is_pending(tmp_path, monkeypatch):
    written_reports(monkeypatch)
    async with VoiceCall(FakeJob(), tmp_path, whisper=[("It is 650.", 0.05)], llm=[(0, [text("Noted.")])]) as c:
        await c.caller.say(0.2)
        await c.until(lambda: c.lines())
        heard = time.monotonic()
        await c.until(lambda: c.speaker.heard)
        assert c.speaker.started_at[0] - heard < 0.15
        assert c.agent._hold.held_secs == 0.0


# --- the hold itself, with its limits shortened

async def test_the_wait_is_bounded():
    speech = CallerSpeech()
    hold = ReplyHold(speech, limit=0.1)
    speech.recognition_started()  # and it never ends
    started = time.monotonic()
    await asyncio.wait_for(hold.settled(), 1.0)
    assert 0.08 <= time.monotonic() - started < 0.5
    started = time.monotonic()
    await hold.settled()  # this reply has waited long enough: not held again
    assert time.monotonic() - started < 0.05


async def test_a_reply_older_than_new_words_waits_to_be_discarded():
    speech = CallerSpeech()
    old = ReplyHold(speech, limit=5.0, discard_secs=0.1)
    speech.recognition_started()
    waiting = asyncio.ensure_future(old.settled())
    await asyncio.sleep(0.02)
    speech.recognition_done("45 minutes.")
    new = ReplyHold(speech)
    await asyncio.wait_for(new.settled(), 0.05)  # the reply to the new words is free
    assert not waiting.done()  # LiveKit interrupts it now; if it did not, it goes on
    await asyncio.wait_for(waiting, 1.0)


async def test_a_segment_waiting_behind_another_counts_as_pending():
    """LiveKit recognises one segment at a time: the caller's second one waits for the first to finish."""
    speech = CallerSpeech(start_secs=0.1)
    for _ in range(2):
        speech.caller_state("speaking")
        assert speech.pending
        speech.caller_state("listening")
    speech.recognition_started()
    speech.recognition_done("")
    assert speech.pending  # the second segment's recognition has not started yet
    speech.recognition_started()
    speech.recognition_done("")
    assert not speech.pending


async def test_a_segment_whose_recognition_never_starts_is_forgotten():
    speech = CallerSpeech(start_secs=0.05)
    speech.caller_state("speaking")
    speech.caller_state("listening")
    started = time.monotonic()
    await asyncio.wait_for(ReplyHold(speech).settled(), 1.0)
    assert time.monotonic() - started < 0.3
    assert not speech.pending


async def test_recognition_that_starts_before_the_state_change_is_not_counted_twice():
    speech = CallerSpeech()
    speech.caller_state("speaking")
    speech.recognition_started()  # the recogniser's VAD stream saw the end of speech first
    speech.caller_state("listening")
    speech.recognition_done("")
    assert not speech.pending


async def test_a_caller_state_stuck_on_speaking_does_not_hold_forever():
    speech = CallerSpeech()
    speech.caller_state("speaking")  # e.g. steady noise, or the microphone closed while they spoke
    await asyncio.wait_for(ReplyHold(speech, speaking_limit=0.1).settled(), 1.0)


# --- review round 2, I2: the discard wait starts only when the caller is quiet and recognised

async def test_new_words_do_not_release_the_reply_while_the_caller_goes_on():
    speech = CallerSpeech()
    hold = ReplyHold(speech, discard_secs=0.1)
    speech.caller_state("speaking")
    waiting = asyncio.ensure_future(hold.settled())
    speech.caller_state("listening")
    speech.recognition_started()
    speech.caller_state("speaking")  # "Sorry," ... and on
    speech.recognition_done("Sorry,")
    await asyncio.sleep(0.3)
    assert not waiting.done()  # still speaking
    speech.caller_state("listening")
    speech.recognition_started()
    await asyncio.sleep(0.3)
    assert not waiting.done()  # still being recognised
    speech.recognition_done("this is 650 rupees.")
    quiet = time.monotonic()
    await asyncio.wait_for(waiting, 1.0)
    assert 0.08 <= time.monotonic() - quiet < 0.5


async def test_the_bounds_hold_after_new_words_too():
    for speaking in (False, True):
        speech = CallerSpeech()
        hold = ReplyHold(speech, limit=0.1, speaking_limit=0.1, discard_secs=0.0)
        speech.recognition_started()
        waiting = asyncio.ensure_future(hold.settled())
        await asyncio.sleep(0)
        speech.recognition_done("Sorry,")
        speech.caller_state("speaking") if speaking else speech.recognition_started()
        await asyncio.wait_for(waiting, 1.0)


async def test_a_tool_call_is_not_run_while_the_caller_corrects_it(tmp_path, monkeypatch):
    """"Sorry," (pause) "it is 45": the held set_price ran with the old value 3.5 s after the first word."""
    written_reports(monkeypatch)
    job = FakeJob()
    said = "Okay, let me write that price down."
    async with VoiceCall(job, tmp_path, whisper=[("It is 20.", 0.05), ("Sorry,", 0.1), ("it is 45.", 0.2)],
                         llm=[(0, [text(said), call("set_price", {"price": 20})])]
                         + [(0, [text("Forty-five, thank you.")])] * 4) as c:
        await c.caller.say(0.2)
        await c.until(lambda: c.speaker.started_at)
        await asyncio.sleep(len(said) * 0.01 - 0.07)
        await c.caller.say(0.25)
        await asyncio.sleep(0.12)
        await c.caller.say(4.2)
        await c.until(lambda: "Forty-five, thank you." in c.speaker.heard)
        assert job.calls == []
