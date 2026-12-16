"""Voicemail recognised by its words (spec 012 US2 scenario 4, FR-006), and nobody speaking for two minutes (T010)."""

import asyncio
from types import SimpleNamespace

import pytest

from livekit_audio_fakes import VoiceCall
from livekit_fakes import FakeJob, text, written_reports
from livekit_web_fakes import FakeClock, settle
from order_agent.heads.livekit.hooks import LiveKitHooks
from order_agent.heads.livekit.phone.live import SILENCE_SECS, LineWatch
from order_agent.heads.livekit.phone.voicemail import VoicemailScreen


@pytest.mark.parametrize("greeting", [
    "Hi, you've reached Bundu Khan. Please leave a message after the tone.",
    "Sorry we can't take your call right now. Leave your name and number and we will call you back.",
    "We are unable to come to the phone at the moment.",
    "Your call has been forwarded to an automatic voice message system.",
    "At the tone, please record your message.",
    "This is the voicemail of Bundu Khan.",
    "Welcome to voice mail",
    "The number you have dialled is not available at the moment. Please try again later.",
    "The person you are trying to reach is currently powered off.",
    "We're closed now. Please leave us a brief message after the beep.",
    "leave a short message",
    "If you would like to leave a message, please stay on the line.",
    "No one is available to take your call.",
    "The person you're trying to reach is not available.",
    "The number you've dialed is not in service.",
    "We are not available right now. Please leave a short voice message.",
    "You have reached the automated voice messaging system.",
    "We can't get to the phone right now.",
    "Please leave your name and number and we'll get back to you.",
])
def test_a_voicemail_greeting(greeting):
    assert VoicemailScreen().heard(greeting)


@pytest.mark.parametrize("line", [
    "You've reached Bundu Khan, how can I help you?",
    "Hello, Bundu Khan restaurant.",
    "Okay, leave it with me.",
    "Malai boti is not available right now.",
    "Sorry, we can't take your order right now, the kitchen is closed.",
    "Do you want to leave a message for the manager?",
    "Would you like to leave a message?",
    "What number can we reach you on?",
    "Can I take a message?",
    "We have chicken karahi, half is 1450.",
    "Could you leave your name and address please?",
    "Could you leave your name and address please",  # the recogniser may lose the question mark
    "Please leave your number and I will confirm the order.",
    "Can you leave me your number in case the line drops?",
    "Did you leave a message earlier?",
    "Did you leave a message earlier",
    "Sorry, our voicemail was on. How can I help?",
    "Would you like to leave a message for the manager?",
    "The manager can't come to the phone, but I can take your order.",
    "The number you called is our Gulberg branch, but we deliver there too.",
    "We are not available for delivery after eleven.",
    "Your order will be at the door when you hear the bell, please leave the gate open.",
    "",
])
def test_not_a_voicemail(line):
    assert not VoicemailScreen().heard(line)


def test_the_words_may_come_in_pieces():
    screen = VoicemailScreen()
    assert not screen.heard("Hello, this is Bundu Khan. Please leave a")
    assert screen.heard("message after the tone.")
    assert screen.found


def test_the_telling_words_may_come_late():
    screen = VoicemailScreen()
    for line in ("Hello.", "You have reached Bundu Khan.", "We are open from noon.", "Until midnight, every day.",
                 "On Fridays we open at two."):
        assert not screen.heard(line)
    assert screen.heard("Please leave a message.")


def test_ordinary_lines_never_add_up_to_a_voicemail():
    screen = VoicemailScreen()
    for line in ("You've reached Bundu Khan.", "Sorry, our voicemail was on.", "How can I help?",
                 "Could you leave your name and address please"):
        assert not screen.heard(line), line


def test_after_a_real_exchange_nothing_is_looked_at():
    screen = VoicemailScreen()
    assert not screen.heard("Hello, Bundu Khan.")
    screen.person()
    assert not screen.heard("Please leave a message after the tone.") and not screen.found


# --- what the call does about it


class Rig:
    def __init__(self) -> None:
        self.log, self.clock = [], FakeClock()
        self.call = SimpleNamespace(job=SimpleNamespace(unavailable_line="I have to go. Goodbye."), finished=False,
                                    finish=self.finish)
        self.session = SimpleNamespace(
            interrupt=lambda *, force: self.log.append(("interrupt", force)),
            say=lambda line, **kwargs: self.log.append(("say", line)))
        self.watch = LineWatch(self.call, self.note, sleep=self.clock.sleep)
        self.watch.attach(SimpleNamespace(session=self.session, hooks=SimpleNamespace(hangup=self.hangup)))

    async def finish(self, outcome, reason):
        self.log.append(("finish", outcome, reason))

    async def note(self, result, detail=""):
        self.log.append(("note", result, detail))

    async def hangup(self):
        self.log.append(("hangup",))

    def says(self, words, interrupted=False):
        self.watch.item_added(SimpleNamespace(item=SimpleNamespace(type="message", role="assistant", text_content=words,
                                                                   interrupted=interrupted)))

    def speaks(self):
        self.watch.caller_state(SimpleNamespace(new_state="speaking"))

    def hears(self, words, is_final=True):
        self.watch.transcribed(SimpleNamespace(transcript=words, is_final=is_final))


async def test_voicemail_hangs_up_without_a_word():
    rig = Rig()
    rig.hears("Please leave a message after the tone.")
    await settle()
    assert rig.log == [("interrupt", True), ("note", "voicemail", ""),
                       ("finish", "call_dropped", "Voicemail answered; no message was left."), ("hangup",)]
    assert rig.watch.machine()
    rig.hears("Beep.")  # once
    await settle()
    assert len(rig.log) == 4


async def test_an_answer_to_the_agents_question_is_a_person():
    """The screen stops at the first real exchange, not after a number of recogniser segments (review I3)."""
    rig = Rig()
    rig.hears("Hello.")
    rig.says("Hello, what do you have in BBQ?", interrupted=True)  # a greeting that talks on cuts the agent off
    rig.speaks()
    rig.hears("We open at noon.")
    rig.says("I would like to order.")  # no question
    rig.speaks()
    rig.hears("On Fridays at two.")
    assert not rig.watch.person_answered
    rig.says("What do you have in BBQ?")
    rig.hears("Until midnight.")  # recognised late: it was said before the question ended
    assert not rig.watch.person_answered
    rig.speaks()
    rig.hears("We have malai boti.")
    assert rig.watch.person_answered
    rig.hears("Please leave a message after the tone.")
    await settle()
    assert rig.log == [] and not rig.watch.machine()


async def test_a_machine_answering_the_agents_question_is_still_a_machine():
    rig = Rig()
    rig.says("Hello, what do you have in BBQ?")
    rig.speaks()
    rig.hears("Please leave a message after the tone.")
    await settle()
    assert rig.watch.machine() and not rig.watch.person_answered


async def test_two_minutes_without_recognised_words_end_the_call_politely():
    assert SILENCE_SECS == 120
    rig = Rig()
    rig.watch.start()
    await rig.clock.advance(100)
    rig.hears("One moment please.")
    rig.hears("", is_final=True)  # hold music: the recogniser found no words
    rig.hears("la la", is_final=False)
    await rig.clock.advance(119)
    assert rig.log == []
    await rig.clock.advance(1)
    assert rig.log == [("note", "answered", "silence"), ("say", "I have to go. Goodbye."),
                       ("finish", "call_dropped", "Nobody spoke on the line for 2 minutes."), ("hangup",)]


async def test_the_watch_stops_with_the_call():
    rig = Rig()
    rig.watch.start()
    rig.watch.stop()
    await rig.clock.advance(300)
    assert rig.log == []
    rig.watch.start()
    rig.call.finished = True  # the goodbye is being said
    await rig.clock.advance(300)
    assert rig.log == []


async def test_a_whole_call_to_a_voicemail_says_nothing(tmp_path, monkeypatch):
    """Scripted audio through the real session and agent: the greeting comes in two parts and the LLM would answer."""
    written_reports(monkeypatch)
    job, notes = FakeJob(), []

    async def note(result, detail=""):
        notes.append(result)

    secret = text("My address is House 12.")
    whisper = [("You have reached Bundu Khan.", 0.1), ("Leave a message after the tone.", 0.2)]
    watches = []
    c = VoiceCall(job, tmp_path, whisper=whisper, llm=[(0.4, [secret]), (0, [secret])], live_hooks=True,
                  machine=lambda: watches[0].machine())
    watch = LineWatch(c.call, note)
    watches.append(watch)
    async with c:
        watch.attach(SimpleNamespace(session=c.session, hooks=LiveKitHooks(c.session, c.agent)))
        c.session.on("user_input_transcribed", watch.transcribed)
        await c.caller.say(0.2)
        await asyncio.sleep(0.2)
        await c.caller.say(0.2)
        await c.until(lambda: c.closed)
    assert c.speaker.heard == [] and notes == ["voicemail"]
    assert c.call.report.outcome == "call_dropped" and "Voicemail" in c.call.report.reason
    assert not any(role == "agent" for role, _ in c.lines())
