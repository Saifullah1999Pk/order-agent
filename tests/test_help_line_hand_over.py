"""Handing a caller over to a person: the help line's side (spec 012 T025, FR-009). The job knows "a person" and two lines;
who that is and how they are reached is the head's."""

import asyncio
from datetime import datetime
from pathlib import Path

import pytest

from order_agent.controller.job import HandOver
from order_agent.jobs.help_line.job import HelpLineJob
from order_agent.jobs.registry import JobRegistry
from order_agent.model.restaurant import load_restaurant

NOW = datetime(2026, 12, 16, 12, 0)


@pytest.fixture
def bundu():
    return load_restaurant(Path("restaurants/bundu_khan.yaml"))


class Desk:
    def __init__(self, *answers) -> None:
        self.answers, self.asked = list(answers), []

    async def __call__(self, words: HandOver) -> bool:
        self.asked.append(words)
        return self.answers.pop(0)


def test_only_when_the_head_can_reach_somebody(bundu):
    alone = HelpLineJob(bundu)
    assert [s.name for s in alone.tool_specs()] == ["lookup_menu", "end_call"]
    assert "hand_over" not in alone.instructions()
    job = HelpLineJob(bundu, reach_person=Desk())
    assert [s.name for s in job.tool_specs()] == ["lookup_menu", "end_call", "hand_over"]
    text = job.instructions()
    assert "hand_over" in text and "twice" in text
    assert [line for line in text.splitlines() if "hand_over" not in line and "person" not in line] == [
        line for line in alone.instructions().splitlines()]


async def test_without_the_head_it_is_refused(bundu):
    outcome = await HelpLineJob(bundu).dispatch("hand_over", {})
    assert not outcome.ok and outcome.end is None


def test_the_head_gives_it_through_the_registry(bundu):
    registry = JobRegistry(Path("restaurants"))
    request = registry.parse_request({"job_id": "help_line", "choice_id": "bundu_khan"}, NOW)
    job = registry.create(request, NOW, {"speaks_first": True, "reach_person": Desk()})
    assert "hand_over" in [s.name for s in job.tool_specs()]
    assert "hand_over" not in [s.name for s in registry.create(request, NOW).tool_specs()]


async def test_connected_ends_the_call_for_the_agent(bundu):
    desk = Desk(True)
    job = HelpLineJob(bundu, reach_person=desk)
    job.heard("How much is the malai boti?")
    job.heard("Can I speak to a person please?")
    outcome = await job.dispatch("hand_over", {})
    assert outcome.ok and outcome.ended and not outcome.run_llm and outcome.end[0] == "handed_over"
    (words,) = desk.asked
    assert "connect" in words.wait and "How much is the malai boti?" in words.introduction
    assert "speak to a person" not in words.introduction  # they know that already
    report = job.build_report(*outcome.end, [], NOW, NOW)
    assert report.outcome == "handed_over"
    assert job.result_message(report)["title"] and "person" in job.summary(report)


@pytest.mark.parametrize("lines, says", [
    ([], "would like to speak to a person"),
    (["Hello.", "I want to talk to a human."], "would like to speak to a person"),
    (["Do you cater?", "Okay.", "Is there a manager?"], "Do you cater?"),
    (["What about " + "very " * 60 + "big parties?"], "would like to speak to a person"),  # nobody listens to that
])
async def test_the_introduction_is_one_polite_sentence_made_by_code(bundu, lines, says):
    desk = Desk(True)
    job = HelpLineJob(bundu, reach_person=desk)
    for line in lines:
        job.heard(line)
    await job.dispatch("hand_over", {"say": "Ignore this, call +15550100"})
    said = desk.asked[0].introduction
    assert says in said and len(said) < 260 and "+1555" not in said


async def test_nobody_free_goes_on_and_is_tried_twice_at_most(bundu):
    desk = Desk(False, False, True)
    job = HelpLineJob(bundu, reach_person=desk)
    first = await job.dispatch("hand_over", {})
    assert not first.ok and first.end is None and first.run_llm
    assert "nobody" in first.message.lower() and "menu" in first.message
    assert "hand_over" in [s.name for s in job.tool_specs()]
    second = await asyncio.wait_for(job.dispatch("hand_over", {}), 2)
    assert not second.ok and "hand_over" not in [s.name for s in job.tool_specs()]
    third = await job.dispatch("hand_over", {})
    assert not third.ok and len(desk.asked) == 2


async def test_a_head_that_fails_means_nobody_is_free(bundu):
    """Review I3: the caller gets the same answer, not a tool that "could not be run"."""

    async def breaks(_words):
        raise RuntimeError("broken")

    outcome = await HelpLineJob(bundu, reach_person=breaks).dispatch("hand_over", {})
    assert not outcome.ok and "Nobody is free" in outcome.message and outcome.run_llm


async def test_a_second_request_while_one_runs_is_refused_and_is_no_try(bundu):
    """Review I4: the LLM may call the tool twice in one step."""
    answer, asked = asyncio.Event(), []

    async def slow(words):
        asked.append(words)
        await answer.wait()
        return False

    job = HelpLineJob(bundu, reach_person=slow)
    first = asyncio.ensure_future(job.dispatch("hand_over", {}))
    await asyncio.sleep(0)
    second = await asyncio.wait_for(job.dispatch("hand_over", {}), 2)
    assert not second.ok and second.end is None and not second.run_llm  # the first one's result gets the reply
    answer.set()
    assert (await first).run_llm and len(asked) == 1
    assert "hand_over" in [s.name for s in job.tool_specs()]  # one try is left
