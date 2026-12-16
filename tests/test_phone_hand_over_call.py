"""Handing over on a whole scripted call (spec 012 T026): the real session, agent and help-line job, with the caller talking
while the staff phone rings."""

import asyncio
from pathlib import Path

import pytest

from livekit_audio_fakes import VoiceCall
from livekit_fakes import call, text
from order_agent.jobs.help_line.job import HelpLineJob
from order_agent.model.restaurant import load_restaurant


SILENT = (0, [text("I should not say this.")])


class PersonCall(VoiceCall):
    def __init__(self, tmp_path, *, connected: bool, deaf: bool = True, **scripts) -> None:
        self.ringing, self.over = asyncio.Event(), asyncio.Event()
        self.busy = False

        async def reach_person(words) -> bool:
            self.busy = True
            if self.deaf:
                self.session.input.set_audio_enabled(False)
            handle = self.session.say(words.wait, allow_interruptions=False, add_to_chat_ctx=False)
            await handle.wait_for_playout()
            self.ringing.set()
            await self.over.wait()
            self.busy = connected
            if self.deaf and not connected:
                self.session.input.set_audio_enabled(True)
            return connected

        job = HelpLineJob(load_restaurant(Path("restaurants/bundu_khan.yaml")), reach_person=reach_person)
        super().__init__(job, tmp_path, live_hooks=True, away=lambda: self.busy, **scripts)
        self.deaf = deaf


@pytest.mark.parametrize("deaf", [True, False])
async def test_the_caller_talks_while_it_rings_and_the_call_is_handed_over(tmp_path, deaf):
    """Review I2. ``deaf`` False: words that were on their way when the agent stopped listening."""
    c = PersonCall(tmp_path, connected=True, deaf=deaf, whisper=[("Can I speak to a person please?", 0.0), ("Are you there?", 0.0)],
                   llm=[(0, [call("hand_over", {})]), SILENT])
    async with c:
        await c.caller.say(0.2)
        await asyncio.wait_for(c.ringing.wait(), 5)
        await c.caller.say(0.3)
        await asyncio.sleep(0.5)
        assert not c.closed and c.job.tools.ended is False  # still ringing: not cancelled by the caller's words
        c.over.set()
        await c.until(lambda: c.closed)
    assert c.speaker.heard == ["One moment please, I'll connect you to a person."]
    assert len(c.llm.requests) == 1 and ("restaurant", "Are you there?") not in c.lines()
    assert c.call.report.outcome == "handed_over"


async def test_nobody_is_free_and_the_agent_goes_on(tmp_path):
    c = PersonCall(tmp_path, connected=False,
                   whisper=[("Can I speak to a person please?", 0.0), ("How much is the naan?", 0.0)],
                   llm=[(0, [call("hand_over", {})]), (0, [text("Nobody is free right now.")]),
                        (0, [text("It is 60 rupees.")])])
    async with c:
        await c.caller.say(0.2)
        await asyncio.wait_for(c.ringing.wait(), 5)
        await c.caller.say(0.2)
        await asyncio.sleep(0.3)
        c.over.set()
        await c.until(lambda: "Nobody is free right now." in c.speaker.heard)
        await c.caller.say(0.2)
        await c.until(lambda: "It is 60 rupees." in c.speaker.heard)
    assert ("restaurant", "How much is the naan?") in c.lines()
