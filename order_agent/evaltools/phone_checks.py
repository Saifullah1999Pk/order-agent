"""What each case of the phone tests must lead to, and whether it did (spec 012 T013): our record of the call, the
conversation's report, and the robot phone's own log, all plain JSON. Code decides; no judge model."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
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
_ENDED_BY = {"hang-up": "robot", "person": "robot", "person-hang-up": "robot",
             "person-early-hang-up": "robot", "voicemail": "far_end"}  # an order: the agent hangs up after its goodbye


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
    for attempt in (a for record in records for a in (*record["attempts"], *record.get("staff_attempts", ()))):
        ended = attempt["ended_at"] or attempt["started_at"]
        lasted = datetime.fromisoformat(ended) - datetime.fromisoformat(attempt["started_at"])
        secs += max(METER_MIN_SECS, lasted.total_seconds())
    return secs / 60


# --- customers phoning the help line (T023, SC-003)

BUSY_SECS = 4.0  # from the caller's first message to the busy signal; about 2 s of it are ours
GREETING_SECS = 2.5  # from the pickup to the agent's first word
CLOCKS_SECS = 10.0  # the robot's machine and ours may disagree by this much
INCOMING = {  # by case; wrong-password never reaches us
    "ask": Expected(("answered",), "completed", "answered"),
    "busy": Expected(("busy",), "not_answered"),
    "hang-up": Expected(("answered",), "dropped", "call_dropped"),
    "silent": Expected(("answered",), "silence", "call_dropped"),
    "person": Expected(("answered",), "handed_over", "handed_over"),
    "person-nobody": Expected(("answered",), "completed", "answered"),
    "person-early-hang-up": Expected(("answered",), "dropped", "call_dropped"),
    "person-hang-up": Expected(("answered",), "dropped", "call_dropped"),
}
STAFF_STOPS_SECS = 5.0  # after the customer has hung up, their phone must not ring on
_STAFF = {  # by what the staff phone plays: its own result, and ours of the attempt
    "staff": ("answered", "answered"), "staff-busy": ("busy", "busy"), "staff-no-answer": ("cancelled", "no_answer"),
    "staff-silent": ("answered", "no_answer"),
}
_PRICE = r"\b790\b|seven hundred (?:and )?ninety"
_GOODBYE = r"\bgood\s?-?bye\b"
_STAFF_HEARD = {  # by the staff, from the agent and then from the customer
    "who is on the line, from the agent": r"\bcustomer\b", "the customer's question": r"\btable for (?:six|6)\b"}
_CUSTOMER_HEARD = {
    "person": {"the staff's answer": r"\b(?:8|eight)\b"},
    "person-nobody": {"that nobody is free": r"\b(?:nobody|no one|no-one|not available|unavailable|not free|busy)\b",
                      "the price of malai boti, 790": _PRICE, "the goodbye": _GOODBYE},
}
_HEARD = {  # what the answers to the robot's questions must contain, as a recogniser writes it
    "the greeting": r"\breached\b",
    "the price of malai boti, 790": _PRICE,
    "that pizza is not on the menu": r"(?:\bnot?\b|n't\b)[^.?!]{0,60}\b(?:menu|pizza|have|sell)|pizza[^.?!]{0,60}(?:\bnot?\b|n't\b)",
    "chicken in the BBQ list": r"\bchicken\b", "mutton in the BBQ list": r"\bmutton\b",
    "beef in the BBQ list": r"\bbeef\b",
    "the goodbye": _GOODBYE,
}


def heard_problems(text: str, wanted: dict[str, str] = _HEARD) -> list[str]:
    """Which of these are missing in what was heard; by default the answers of the case "ask"."""
    return [f"not heard: {what}" for what, words in wanted.items() if not re.search(words, text, re.I)]


def incoming_records(log: list[dict], records: list[dict]) -> list[dict]:
    """Of all records, those of the calls in this log, by when they came in."""
    first = min(datetime.fromisoformat(e["started_at"]) for e in log) - timedelta(seconds=CLOCKS_SECS)
    last = max(datetime.fromisoformat(e["ended_at"]) for e in log) + timedelta(seconds=CLOCKS_SECS)
    ours = [r for r in records if r["direction"] == "incoming" and first <= datetime.fromisoformat(r["started_at"]) <= last]
    return sorted(ours, key=lambda r: r["started_at"])


def check_incoming(log: list[dict], records: list[dict], report_of: Callable[[str], dict | None],
                   hear: Callable[[str], str] | None,
                   first_word: Callable[[str], float | None] | None, staff_log: list[dict] = (),
                   hear_staff: Callable[[str], str] | None = None) -> list[tuple[str, list[str]]]:
    """(case, what is wrong with it) for every call in the robot caller's log. ``records``: ours of the same calls, in
    order; ``hear``: the words in one of the robot's sound files, ``first_word``: when they start; None: not checked by ear;
    ``staff_log``, ``hear_staff``: the same of the robot that plays the staff phone."""
    results, waiting = [], list(records)
    for seen in sorted(log, key=lambda e: e["started_at"]):
        case = seen["case"]
        if case == "wrong-password":
            refused = (seen["result"], seen["code"]) == ("refused", 401)
            results.append((case, [] if refused else [f"{seen['result']} {seen['code']}, must be refused 401"]))
            continue
        record = waiting.pop(0) if waiting else None
        report = report_of(record["report"]) if record and record["report"] else None
        problems = check_call(INCOMING[case], record, report)
        want = "busy" if case == "busy" else "answered"
        if seen["result"] != want:
            problems.append(f"the robot: {seen['result']} {seen['code']}, must be {want}")
        elif case == "busy":
            if seen["reply_secs"] > BUSY_SECS:
                problems.append(f"the busy signal came after {seen['reply_secs']} s")
        else:
            if seen["ended_by"] != _ENDED_BY.get(case, "far_end"):
                problems.append(f"the robot says {seen['ended_by']!r} ended the call")
            if record is not None and abs(seen["talk_secs"] - (record["talk_secs"] or 0)) > TALK_TOLERANCE_SECS:
                problems.append(f"{record['talk_secs']} s of talk, the robot says {seen['talk_secs']}")
        if case == "ask" and report is not None:
            found = {(look["item"], look["price_pkr"]) for look in report["lookups"] if look["found"]}
            if not any(item == "malai boti" and price is not None and Decimal(price) == 790 for item, price in found):
                problems.append("the price of malai boti was not looked up")
            if not any(item == "BBQ" for item, _ in found):
                problems.append("the BBQ section was not looked up")
        if first_word is not None and seen["result"] == want == "answered":
            waited = first_word(seen["sound"])
            if waited is None or waited > GREETING_SECS:
                problems.append("the agent was never heard" if waited is None else f"the greeting came after {waited:.1f} s")
        if case == "ask" and hear is not None and want == seen["result"]:
            problems += heard_problems(hear(seen["sound"]))
        if case in _CUSTOMER_HEARD and hear is not None and want == seen["result"]:
            problems += heard_problems(hear(seen["sound"]), _CUSTOMER_HEARD[case])
        if case.startswith("person") and record is not None:
            problems += _staff_problems(seen, record, staff_log, hear_staff)
        results.append((case, problems))
    if waiting:
        results.append(("records", [f"{len(waiting)} record(s) of calls the robot did not make"]))
    return results


def _staff_problems(seen: dict, record: dict, staff_log: list[dict], hear: Callable[[str], str] | None) -> list[str]:
    """Where our record and the staff phone's log of the same call do not tell the same story. Both robots run on one
    machine, so their clocks agree."""
    case, problems = seen["case"], []
    if record["handed_over"] != (case == "person"):
        problems.append(f"handed over: {record['handed_over']}")
    rang = [e for e in staff_log if seen["started_at"] <= e["started_at"] <= seen["ended_at"]]
    if case == "person-early-hang-up":
        if rang:
            problems.append("the staff phone rang for a caller who had left")
        if any((a["result"], a["detail"]) != ("no_answer", "cancelled") for a in record["staff_attempts"]):
            problems.append("our record has a staff attempt that was not cancelled")
        return problems
    ours = [a["result"] for a in record["staff_attempts"]]
    if not rang or len(rang) != len(ours):
        return [*problems, f"we rang the staff {len(ours)} times, their phone saw {len(rang)} calls"]
    for entry, result in zip(rang, ours):
        if (entry["result"], result) != _STAFF.get(entry["case"]):
            problems.append(f"the staff phone ({entry['case']}) saw {entry['result']}, we have {result}")
    if case == "person-hang-up":
        rang_on = datetime.fromisoformat(rang[-1]["ended_at"]) - datetime.fromisoformat(seen["ended_at"])
        if rang_on.total_seconds() > STAFF_STOPS_SECS:
            problems.append(f"the staff phone rang on for {rang_on.total_seconds():.0f} s")
    if case == "person" and hear is not None and rang[-1]["sound"]:
        problems += [f"by the staff, {problem}" for problem in heard_problems(hear(rang[-1]["sound"]), _STAFF_HEARD)]
    return problems
