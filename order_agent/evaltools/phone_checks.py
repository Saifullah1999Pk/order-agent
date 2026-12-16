"""What each case of the phone tests must lead to, and whether it did (spec 012 T013): our record of the call, the
conversation's report, and the robot phone's own log, all plain JSON. Code decides; no judge model."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from order_agent.evaltools.robot_phone.scripts import CASES

UNREACHABLE = "unreachable"  # no robot there at all; it cannot be told apart from a phone nobody answers
ORDERS = ("order-karahi", "order-mutton", "order-karahi", "order-mutton", "order-karahi")  # SC-001
FAILED = ("busy", "no-answer", "declined", "voicemail", "hang-up", UNREACHABLE)  # SC-002: each 3 times
METER_MIN_SECS = 10.0  # LiveKit counts at least this much per call
TALK_TOLERANCE_SECS = 10.0  # our time runs until the agent has closed the call, up to about 6 s after the phone left
SILENT_SECS = 0.2  # a click on the line is not speech
_AS_THE_ROBOT_SAW_IT = {"answered": "answered", "voicemail": "answered", "busy": "busy", "declined": "declined",
                        "no_answer": "cancelled"}
_ENDED_BY = {"hang-up": "robot", "voicemail": "far_end"}  # an order: the agent hangs up after its goodbye


@dataclass(frozen=True)
class Expected:
    attempts: tuple[str, ...]
    how_ended: str
    outcome: str = "no_report"
    total: int = 0


def expectations(*, attempts: int) -> dict[str, Expected]:
    """By case; ``attempts``: how often the settings let the agent try."""
    table = {name: Expected(("busy", "answered") if case.busy_first else ("answered",), "completed", "ordered", case.total)
             for name, case in CASES.items() if case.total}
    table |= {
        "busy": Expected(("busy",) * attempts, "not_answered"),
        "no-answer": Expected(("no_answer",) * attempts, "not_answered"),
        UNREACHABLE: Expected(("no_answer",) * attempts, "not_answered"),
        "declined": Expected(("declined",), "not_answered"),
        "voicemail": Expected(("voicemail",), "voicemail", "call_dropped"),
        "hang-up": Expected(("answered",), "dropped", "call_dropped"),
    }
    return table


def plan(only: list[str] | None = None, repeat: int = 3) -> list[str]:
    """The cases to call, in order: the whole set, or only these, each ``repeat`` times."""
    if not only:
        return [*ORDERS, "busy-once", *(case for case in FAILED for _ in range(repeat))]
    known = expectations(attempts=1)
    if unknown := [case for case in only if case not in known]:
        raise ValueError(f"unknown case(s): {', '.join(unknown)}; there are: {', '.join(known)}")
    return [case for case in only for _ in range(repeat)]


def check_call(expected: Expected, record: dict | None, report: dict | None) -> list[str]:
    """What is wrong with one call; nothing: it went as it must."""
    if record is None:
        return ["there is no record of the call"]
    problems = []

    def same(what: str, got: object, want: object) -> None:
        if got != want:
            problems.append(f"{what}: {got!r}, must be {want!r}")

    same("state", record["state"], "finished")
    same("attempts", tuple(a["result"] for a in record["attempts"]), expected.attempts)
    same("result", record["result"], expected.attempts[-1])
    same("how it ended", record["how_ended"], expected.how_ended)
    same("outcome", record["outcome"], expected.outcome)
    if expected.outcome == "no_report":
        same("report", record["report"], "")
        return problems
    if report is None:
        return [*problems, "the conversation report is missing"]
    same("the report's outcome", report["outcome"], expected.outcome)
    if expected.total:
        total = report["quoted_total_pkr"]
        same("the confirmed total", None if total is None else Decimal(total), Decimal(expected.total))
        same("how many dishes", [item["quantity"] for item in report["items"]], [1])
    if expected.how_ended == "voicemail" and any(line["role"] == "agent" for line in report["transcript"]):
        problems.append("the agent spoke to a voicemail")
    return problems


def compare_with_robot(calls: list[tuple[str, dict]], robot_log: list[dict]) -> list[str]:
    """Where our records ((case, record), in the order they were made) and the robot's log do not tell the same story
    (SC-005)."""
    ours = [(case, record, attempt) for case, record in calls if case != UNREACHABLE for attempt in record["attempts"]]
    problems = []
    if len(ours) != len(robot_log):
        problems.append(f"we dialled the robot {len(ours)} times, it saw {len(robot_log)} calls")
    for number, ((case, record, attempt), seen) in enumerate(zip(ours, robot_log), 1):
        want = (case, _AS_THE_ROBOT_SAW_IT.get(attempt["result"], attempt["result"]))
        if (seen["case"], seen["result"]) != want:
            problems.append(f"dialling {number}: the robot saw {seen['case']} {seen['result']}, we have {' '.join(want)}")
            continue
        if want[1] != "answered":
            continue
        if seen["ended_by"] != _ENDED_BY.get(case, "far_end"):
            problems.append(f"dialling {number} ({case}): the robot says {seen['ended_by']!r} ended the call")
        if abs(seen["talk_secs"] - (record["talk_secs"] or 0)) > TALK_TOLERANCE_SECS:
            problems.append(f"dialling {number} ({case}): {record['talk_secs']} s of talk, the robot says {seen['talk_secs']}")
        if case == "voicemail" and seen["heard_secs"] > SILENT_SECS:
            problems.append(f"dialling {number}: the voicemail recorded {seen['heard_secs']} s of speech")
    return problems


def sip_minutes(records: list[dict]) -> float:
    """The phone minutes these calls used at most: every attempt, ringing included (SC-008)."""
    secs = 0.0
    for attempt in (a for record in records for a in record["attempts"]):
        ended = attempt["ended_at"] or attempt["started_at"]
        lasted = datetime.fromisoformat(ended) - datetime.fromisoformat(attempt["started_at"])
        secs += max(METER_MIN_SECS, lasted.total_seconds())
    return secs / 60
