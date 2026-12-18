"""HelpLineJob: answer the phone for one restaurant and answer menu questions (spec 011 Stage 2, User Story 2).

The answering role: the caller speaks first, unless the head asks for a greeting (``speaks_first``). The agent answers
only from the restaurant file, through the lookup_menu tool (tools.py), and the spoken-price guard (guard.py) drops any
sentence with an amount the file does not hold. The caller ends the call: after their goodbye the agent says the closing
line and calls end_call (outcome "answered"); the closing line itself also ends the call in code, as the restaurant
job's goodbye lines do, in case the LLM forgets end_call, and an end_call without it is refused once (tools.py). A caller
who hangs up first gives a call_dropped report with the lookups kept (FR-004).
"""

import re
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Literal

from order_agent.controller.job import Job, OnceLine, Opening, ReachPerson
from order_agent.controller.toolspecs import ToolSpec
from order_agent.controller.tools import ToolOutcome
from order_agent.jobs.help_line.guard import PriceGuard
from order_agent.jobs.help_line.report import (ANSWERED, DROPPED, HANDED_OVER, HelpLineReport, caller_transcript, result_message,
                                               summarise)
from order_agent.jobs.restaurant_order.hint import COMMON_DISHES
from order_agent.jobs.help_line.tools import CLOSING_LINE, HAND_OVER_SPEC, TOOL_SPECS, HelpLineTools, is_agents_goodbye
from order_agent.model.report import TranscriptLine
from order_agent.model.restaurant import Restaurant

UNAVAILABLE_LINE = "I'm sorry, I can't answer questions right now. Please call again later. Goodbye."
SILENCE_LINE = "I can't hear you, so I'll end the call. Please call again. Goodbye."
NUDGE_TEXT = ("Your last turn said nothing out loud. Answer the caller's last question now in one or two short "
              "sentences; look it up with lookup_menu first if you have not.")

GREETING = "Hello, you have reached {name}. How can I help you?"
OPENING_TEXT = 'The caller is on the line and waits for you. Say exactly: "{greeting}"'
CALLER_FIRST = "The caller speaks first. When they say hello, greet them with the restaurant's name and ask how you can help."
AGENT_FIRST = 'You speak first, with "{greeting}" Greet the caller only once.'
PERSON = ("\n- When the caller asks for a person, or when you had no useful answer for them twice in a row, call hand_over at "
          "once. If nobody is free, say so and go on helping.")

PROMPT = """You answer the phone for {name}, a restaurant ({cuisine}). Callers ask about the menu: dishes, prices, \
the delivery fee, tax and the minimum order. This line answers questions only; it takes no orders (if asked, say so \
and that they can order through the usual way).

How you answer:
- {first_words}
- Answer only from the restaurant's menu file, through the lookup_menu tool. Before you answer about a dish, a menu \
section or a fee, look it up with lookup_menu, even if you think you know. You know no prices yourself.
- Say only the prices lookup_menu gave you, each dish's own price. Never guess, round or add up prices, and never \
give a total for several dishes.
- If lookup_menu says something is not on the menu, say plainly that it is not on the menu, with no price. You may \
offer a similar dish the result names, after looking it up.
- If lookup_menu says the menu file does not say something (what is spicy or vegetarian, for example), say you have no \
such information. Never guess it.
- When a caller asks what a section has, name every dish in it, even if that takes a longer sentence. Say a dish's \
size when the result gives one.
- The menu sections are: {sections}. Delivery takes about {minutes} minutes.
- Speak as on a phone: one or two short, plain sentences per turn. No lists, symbols or markdown. Say amounts in \
rupees.{person}

Ending the call:
- The caller ends the call. Never end it while they may still have a question.
- When the caller says goodbye (or that is all), say exactly: "{closing}" Always say this line out loud \
before you call end_call; never end the call in silence."""


def stt_hint(restaurant: Restaurant) -> str:
    """The local Whisper prompt: the restaurant's dish names, as the restaurant job's menu hint is built (sizes in
    brackets dropped). It is a menu hint, so the voice head's stricter menu echo test applies (its default)."""
    names = [re.sub(r"\s+", " ", re.sub(r"\([^)]*\)", " ", n)).strip() for n in restaurant.item_names()]
    unique = list(dict.fromkeys(n for n in names if n))
    return f"Restaurant order: {', '.join(unique)}."


class HelpLineJob(Job):
    job_id = "help_line"
    role: Literal["calling", "answering"] = "answering"
    opening: Opening | None = None  # the caller speaks first
    unavailable_line = UNAVAILABLE_LINE
    silence_line = SILENCE_LINE

    def __init__(self, restaurant: Restaurant, *, clock: Callable[[], datetime] = datetime.now,
                 speaks_first: bool = False, reach_person: ReachPerson | None = None) -> None:
        self.restaurant = restaurant
        self.greeting = GREETING.format(name=restaurant.name)
        if speaks_first:
            self.opening = Opening(0.0, OPENING_TEXT.format(greeting=self.greeting), line=self.greeting)
        self.tools = HelpLineTools(restaurant, clock=clock, reach_person=reach_person)
        self.closing_line = self.tools.closing_line
        self.guard = PriceGuard.for_restaurant(restaurant)
        self._end_after_line: Callable[[str, str], bool] | None = None

    def bind(self, end_after_line: Callable[[str, str], bool]) -> None:
        self._end_after_line = end_after_line

    # --- words

    def instructions(self) -> str:
        r = self.restaurant
        first_words = CALLER_FIRST if self.opening is None else AGENT_FIRST.format(greeting=self.greeting)
        return PROMPT.format(name=r.name, cuisine=r.cuisine, sections=", ".join(s.name for s in r.menu),
                             minutes=r.delivery_minutes, closing=self.closing_line, first_words=first_words,
                             person=PERSON if self.tools.can_hand_over else "")

    def tool_specs(self) -> tuple[ToolSpec, ...]:
        return (*TOOL_SPECS, HAND_OVER_SPEC) if self.tools.can_hand_over else TOOL_SPECS

    def nudge_text(self) -> str:
        return NUDGE_TEXT

    def stt_hint(self) -> str:
        return stt_hint(self.restaurant)

    def key_terms(self) -> tuple[str, ...]:
        return COMMON_DISHES

    def spoken_text(self, sentence: str) -> str:
        return self.guard(sentence)

    def once_lines(self) -> tuple[OnceLine, ...]:
        return (OnceLine(self.closing_line, self._closing_said),)

    def _closing_said(self) -> bool:
        """The closing line has been said: after the caller's goodbye it ends the call as answered (ignored before,
        so it may be said again later)."""
        if not self.tools.goodbye_heard or self.tools.ended or self._end_after_line is None:
            return False
        self.tools.closing_said = True  # an end_call after it needs no second goodbye
        if not self._end_after_line(ANSWERED, "the caller said goodbye"):
            return False
        self.tools.ended = True  # a later end_call is refused: the call is over
        return True

    # --- conversation events

    def heard(self, text: str) -> None:
        self.tools.heard(text)

    def said(self, text: str, *, spoken: bool = True) -> None:
        if self.tools.goodbye_heard and is_agents_goodbye(text):
            self.tools.closing_said = True  # in its own words: end_call needs no second goodbye

    # --- tools

    async def dispatch(self, tool: str, arguments: Mapping | None) -> ToolOutcome:
        return await self.tools.dispatch(tool, arguments)

    # --- report

    def build_report(
        self, outcome: str, reason: str, transcript: list[TranscriptLine], started_at: datetime, ended_at: datetime
    ) -> HelpLineReport:
        if outcome not in (ANSWERED, DROPPED, HANDED_OVER):
            raise ValueError(f"not a help-line outcome: {outcome!r}")
        return HelpLineReport(outcome=outcome, reason=reason, restaurant_id=self.restaurant.id,
                              lookups=list(self.tools.lookups), blocked_sentences=list(self.guard.blocked),
                              transcript=caller_transcript(transcript), started_at=started_at, ended_at=ended_at)

    def summary(self, report: HelpLineReport) -> str:
        return summarise(report, self.restaurant.name)

    def dropped_reason(self) -> str:
        return f"the caller hung up before saying goodbye, after {len(self.tools.lookups)} lookup(s)"

    def result_message(self, report: HelpLineReport) -> dict:
        return result_message(report, self.job_id)
