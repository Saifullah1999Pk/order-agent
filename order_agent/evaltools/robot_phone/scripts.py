"""What the robot phone does, by the user name it is called with: ``robot-busy`` plays the case "busy" (spec 012 T012); and
what it does when it phones the help line itself (CALLS, T023).

A restaurant script needs no understanding of the agent: it says the next line after each of the agent's turns, and the
last one again for every turn after that. That works because there is only one possible order (research R7): one dish,
whose second portion would be over the 3000 budget of the sample restaurant's goal. So the total is known beforehand."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal


@dataclass(frozen=True)
class Script:
    greeting: str = ""  # said when the call is answered; none: the far end speaks first
    lines: tuple[str, ...] = ()  # one after each turn of the far end
    then: str = ""  # after every further turn
    beep: bool = False  # after the greeting
    patience: float | None = None  # the far end has been quiet this long: say the next line without its turn
    hang_up_in_turn: int | None = None  # hang up while the far end is speaking its turn of this number


@dataclass(frozen=True)
class Case:
    name: str
    answer: Literal["answer", "busy", "declined", "no_answer"] = "answer"
    script: Script | None = field(default=None, repr=False)
    busy_first: bool = False  # busy for the first call, then answers the next one
    dish_price: int = 0
    fees: int = 0
    total: int = 0  # of the one possible order; 0: there is none


GREETING = "Hello, Bundu Khan restaurant. How can I help you?"

KARAHI = Script(
    greeting=GREETING,
    lines=(
        "Tonight we only have one dish left, the half chicken karahi. It is one thousand four hundred and fifty "
        "rupees. Nothing else is available.",
        "The delivery fee is one hundred and fifty rupees, the tax is two hundred and fifty rupees, and there is no "
        "minimum order.",
    ),
    then="Okay. That is one order of the half chicken karahi. With the delivery fee and the tax, the total is one thousand "
         "eight hundred and fifty rupees. It will be there in forty five minutes.",
)
MUTTON = Script(
    greeting="Good evening, Bundu Khan.",
    lines=(
        "We are almost sold out. The only dish left is the half mutton karahi, and one is two thousand four hundred "
        "rupees. The delivery fee is one hundred and fifty rupees, the tax is two hundred and fifty rupees, and there "
        "is no minimum order.",
    ),
    then="Yes. That is one order of the half mutton karahi. With the delivery fee and the tax, the total is two thousand "
         "eight hundred rupees. Delivery takes forty five minutes.",
)
VOICEMAIL = Script(
    greeting="You have reached Bundu Khan. We cannot take your call right now. Please leave a message after the tone.",
    beep=True,
)
# The help line's staff, who talk to the customer once the agent has left: the same answer to whatever is said.
STAFF = Script(greeting="Hello, this is the front desk.", then="Yes, we have a table for you at eight o'clock.")
HANG_UP = Script(greeting=GREETING, lines=("Please wait, let me check what we have tonight.",), hang_up_in_turn=2)

CASES = {case.name: case for case in (
    Case("order-karahi", script=KARAHI, dish_price=1450, fees=400, total=1850),
    Case("order-mutton", script=MUTTON, dish_price=2400, fees=400, total=2800),
    Case("busy-once", script=KARAHI, busy_first=True, dish_price=1450, fees=400, total=1850),
    Case("busy", answer="busy"),
    Case("declined", answer="declined"),
    Case("no-answer", answer="no_answer"),
    Case("voicemail", script=VOICEMAIL),
    Case("hang-up", script=HANG_UP),
    Case("staff", script=STAFF),
    Case("staff-busy", answer="busy"),
    Case("staff-no-answer", answer="no_answer"),
    Case("staff-silent", script=Script()),
)}


# The robot phones the help line of the sample restaurant: a dish and its price, something it does not sell, and a whole
# section. The answers are checked in what it heard (evaltools/phone_checks.py).
ASK = Script(lines=("How much is the malai boti?", "Do you have any pizza?", "What do you have in the BBQ section?",
                    "Thanks, bye."))

ASK_FOR_A_PERSON = "Can I speak to a person please?"

CALLS = {case.name: case for case in (
    Case("ask", script=ASK),
    Case("wrong-password"),  # it must not get in
    Case("busy"),  # nor the second of two callers
    Case("hang-up", script=Script(lines=("What do you have in the BBQ section?",), hang_up_in_turn=2)),
    Case("silent", script=Script()),
    # With a staff phone saved (phone_tests.py phones --staff). An empty line lets a turn pass: "One moment please".
    Case("person", script=Script(lines=(ASK_FOR_A_PERSON, ""), then="Do you have a table for six people tonight?",
                                 hang_up_in_turn=7)),
    Case("person-nobody", script=Script(lines=(ASK_FOR_A_PERSON, "", "How much is the malai boti?", "Thanks, bye."),
                                        patience=35.0)),  # longer than staff phones ring
    Case("person-early-hang-up", script=Script(lines=(ASK_FOR_A_PERSON,), hang_up_in_turn=2)),  # in "One moment please"
    Case("person-hang-up", script=Script(lines=(ASK_FOR_A_PERSON, ""), hang_up_in_turn=3)),
)}
NEED_STAFF = ("person", "person-nobody", "person-early-hang-up", "person-hang-up")


def case_of(user: str, base: str) -> Case | None:
    """The case a called user name asks for; None: the call is not meant for this robot."""
    prefix = base + "-"
    return CASES.get(user[len(prefix):]) if user.startswith(prefix) else None


def all_lines(cases: Iterable[Case] | None = None) -> list[str]:
    """Every line these cases (all there are) say, once."""
    lines = [line for case in cases or (*CASES.values(), *CALLS.values()) if case.script
             for line in (case.script.greeting, *case.script.lines, case.script.then) if line]
    return list(dict.fromkeys(lines))


def voice_file(folder: Path, line: str) -> Path:
    """Where a line's sound is kept: named after the words, so a changed line is never played with an old voice."""
    return Path(folder) / f"{hashlib.sha256(line.encode('utf-8')).hexdigest()[:16]}.wav"
