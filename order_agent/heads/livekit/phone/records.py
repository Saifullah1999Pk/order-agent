"""One JSON record per phone call, in ``reports/phone/`` (spec 012 US5, FR-011). Only the web app writes them: it
outlives an agent that crashes, so every record gets closed. A record names the saved phone, never its address.

An incoming call names our line and has one attempt: it rings, and is answered, or the caller gives up or hears busy.

A handover adds the staff phone and its attempts; from the moment both are connected ``handed_over`` is true.

how_ended: completed, handed_over (the two talked until one of them hung up), dropped (the far end hung up, or the job gave
up without an ending), silence, voicemail,
not_answered, cancelled (the tester stopped it), time_limit or fault.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from loguru import logger

from order_agent.heads.livekit.phone.line import HelpLine
from order_agent.heads.livekit.phone.phones import SavedPhone
from order_agent.heads.livekit.phone.results import (
    ANSWERED,
    BUSY,
    CANCELLED,
    FAULT,
    INCOMING,
    NO_ANSWER,
    OUTGOING,
    VOICEMAIL,
)

NO_REPORT = "no_report"
HANDED_OVER = "handed_over"
_CALL_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


@dataclass
class Attempt:
    number: int
    started_at: str
    answered_at: str | None = None
    ended_at: str | None = None
    result: str = ""  # one of ATTEMPT_RESULTS once it has ended or was answered
    detail: str = ""  # the SIP or LiveKit code behind a failure


@dataclass
class PhoneRecord:
    call_id: str
    direction: str
    phone: dict  # {"id", "name"}
    job_id: str
    choice_id: str
    attempts_allowed: int
    started_at: str
    state: str = "open"  # open | finished
    step: str = "starting"  # what the page shows: starting, then the agent's last status
    attempts: list[Attempt] = field(default_factory=list)
    result: str = ""
    how_ended: str = ""
    talk_secs: float | None = None
    handed_over: bool = False
    staff: dict | None = None  # {"id", "name"} of the phone a caller was to be handed over to
    staff_attempts: list[Attempt] = field(default_factory=list)
    outcome: str = NO_REPORT  # the conversation's own report
    report: str = ""
    ended_at: str | None = None


class PhoneRecords:
    def __init__(self, folder: Path, *, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self._folder = Path(folder)
        self._now = now
        self._left: list[PhoneRecord] = []  # open ones from before this start, until they are closed
        self._last: PhoneRecord | None = None  # the current or last call, also when it could not be written

    def open(self, call_id: str, phone: SavedPhone, *, job_id: str, choice_id: str, attempts_allowed: int,
             direction: str = OUTGOING) -> PhoneRecord:
        record = self._new(call_id, phone, job_id, choice_id, attempts_allowed, direction)
        self._last = record
        self._write(record)
        return record

    def open_incoming(self, call_id: str, *, job_id: str, choice_id: str) -> PhoneRecord:
        """A customer's call that will be answered: it rings."""
        record = self._incoming(call_id, job_id, choice_id)
        self._last = record
        self._write(record)
        return record

    def busy(self, call_id: str, *, job_id: str, choice_id: str) -> None:
        """A customer who hears the busy signal: one finished record. The call in progress stays the current one."""
        if self.find(call_id) is not None:
            return
        record = self._incoming(call_id, job_id, choice_id)
        record.attempts[0].result = BUSY
        self.close(record)

    def _incoming(self, call_id: str, job_id: str, choice_id: str) -> PhoneRecord:
        record = self._new(call_id, HelpLine(), job_id, choice_id, 1, INCOMING)
        record.attempts.append(Attempt(1, record.started_at))
        record.step = "ringing"
        return record

    def _new(self, call_id: str, phone: SavedPhone | HelpLine, job_id: str, choice_id: str, attempts_allowed: int,
             direction: str) -> PhoneRecord:
        return PhoneRecord(call_id, direction, {"id": phone.id, "name": phone.name}, job_id, choice_id,
                           attempts_allowed, self._stamp())

    def status(self, record: PhoneRecord, status: str, attempt: int, result: str = "", detail: str = "") -> None:
        """The agent's status post. ``finished`` after an answer says what the call turned out to be."""
        if record.state != "open":
            return
        now = self._stamp()
        if status == "dialling" and len(record.attempts) < attempt:
            if record.attempts and record.attempts[-1].ended_at is None:  # the post about its end was lost
                before = record.attempts[-1]
                before.ended_at, before.result, before.detail = now, NO_ANSWER, "status lost"
            record.attempts.append(Attempt(len(record.attempts) + 1, now))
        last = record.attempts[-1] if record.attempts else None
        if status == "ringing" and record.step != "dialling":
            return  # it came late: the attempt is already over or answered
        if last is not None and status == ANSWERED:
            last.answered_at, last.result = now, ANSWERED
        elif last is not None and status in ("waiting_retry", "finished"):
            last.ended_at = now
            last.result, last.detail = result or last.result or FAULT, detail
        if status == "finished":
            record.result = result or FAULT
        record.step = status
        self._write(record)

    def staff_rings(self, record: PhoneRecord, staff: SavedPhone) -> None:
        record.staff = {"id": staff.id, "name": staff.name}
        record.staff_attempts.append(Attempt(len(record.staff_attempts) + 1, self._stamp()))
        self._write(record)

    def staff_finished(self, record: PhoneRecord, result: str, detail: str) -> None:
        """Nobody was free."""
        if record.staff_attempts and record.staff_attempts[-1].ended_at is None:
            last = record.staff_attempts[-1]
            last.ended_at, last.result, last.detail = self._stamp(), result or FAULT, detail
            self._write(record)

    def hand_over(self, record: PhoneRecord) -> None:
        """The caller and the person are connected."""
        record.handed_over = True
        if record.staff_attempts:
            last = record.staff_attempts[-1]
            last.answered_at, last.result = self._stamp(), ANSWERED
        self._write(record)

    def take_back(self, record: PhoneRecord) -> None:
        """The agent did not hear that the call was ours, and goes on with it."""
        if record.handed_over:
            record.handed_over = False
            if record.staff_attempts and record.staff_attempts[-1].ended_at is None:
                record.staff_attempts[-1].result = ""
            self._write(record)

    def keep_report(self, record: PhoneRecord, outcome: str, report: str) -> None:
        """The conversation with the agent is over; the call is not."""
        record.outcome, record.report = outcome, report
        self._write(record)

    def close(self, record: PhoneRecord, *, outcome: str = NO_REPORT, report: str = "", how_ended: str = "") -> None:
        """The call is over; the first close counts. Without ``how_ended`` it follows from what was posted."""
        if record.state != "open":
            return
        record.outcome, record.report = outcome, report
        last = record.attempts[-1] if record.attempts else None
        talked = outcome not in ("", NO_REPORT)
        if last is not None and not last.result:  # still dialling, or the post that said "answered" was lost
            last.result = ANSWERED if talked else NO_ANSWER if how_ended == CANCELLED else FAULT
            last.detail = last.detail or (how_ended if not talked else "")
        record.how_ended = how_ended or self._ending(record, last, outcome, talked)
        if record.how_ended in (FAULT, CANCELLED):
            record.result = record.how_ended
        elif not record.result:
            record.result = last.result if last is not None else FAULT
        record.ended_at = self._stamp()
        if last is not None:
            last.ended_at = last.ended_at or record.ended_at
        if record.staff_attempts and (staff := record.staff_attempts[-1]).ended_at is None:
            staff.ended_at = record.ended_at
            if not staff.result:
                staff.result, staff.detail = NO_ANSWER, CANCELLED
        record.talk_secs = self._talked(last)
        record.state = record.step = "finished"
        self._write(record)

    def late_report(self, call_id: str, outcome: str, report: str) -> None:
        """The conversation report of a call that is not going on any more: closed before the agent could say it had one,
        or left behind by the web app before this one."""
        known = (self._last, *self._left)
        record = next((r for r in known if r is not None and r.call_id == call_id), None)
        if record is None and (data := self.find(call_id)) is not None:
            record = self._from(data)
        if record is not None and not record.report and (record.state == "finished" or record in self._left):
            record.outcome, record.report = outcome, report
            self._write(record)

    def current(self, call_id: str) -> dict | None:
        """The record of the current or last call, from memory, else the saved one."""
        if self._last is not None and self._last.call_id == call_id:
            return asdict(self._last)
        return self.find(call_id)

    def find(self, call_id: str) -> dict | None:
        """The saved record of this call."""
        if not _CALL_ID.fullmatch(call_id):
            return None
        return next((r for p in self._folder.glob(f"*-{call_id}.json") if (r := self._read(p)) is not None), None)

    def left_open(self) -> list[PhoneRecord]:
        """The calls nobody finished: the web app stopped during them."""
        self._left = []
        for path in sorted(self._folder.glob("*.json")):
            data = self._read(path)
            if data is None or data.get("state") != "open":
                continue
            if (record := self._from(data)) is not None:
                self._left.append(record)
        return list(self._left)

    @staticmethod
    def _from(data: dict) -> PhoneRecord | None:
        try:
            attempts = {name: [Attempt(**a) for a in data.get(name, [])] for name in ("attempts", "staff_attempts")}
            return PhoneRecord(**{**data, **attempts})
        except (KeyError, TypeError):
            logger.warning(f"The phone record of call {data['call_id']} cannot be read; left as it is")
            return None

    def close_left(self, record: PhoneRecord) -> None:
        """Closes one of them as a fault. How long people talked is not known."""
        self.close(record, how_ended=FAULT, outcome=record.outcome, report=record.report)
        record.talk_secs = None
        self._write(record)

    @staticmethod
    def _ending(record: PhoneRecord, last: Attempt | None, outcome: str, talked: bool) -> str:
        if record.result == VOICEMAIL:
            return VOICEMAIL
        if record.handed_over:
            return HANDED_OVER
        if last is None or last.result == FAULT:
            return FAULT
        if last.result != ANSWERED:
            return "not_answered"
        if last.detail:
            return last.detail  # the agent said why it ended the call: silence
        return FAULT if not talked else "dropped" if outcome == "call_dropped" else "completed"

    @staticmethod
    def _talked(last: Attempt | None) -> float:
        if last is None or last.answered_at is None or last.ended_at is None:
            return 0
        return round((datetime.fromisoformat(last.ended_at) - datetime.fromisoformat(last.answered_at)).total_seconds(), 1)

    def _stamp(self) -> str:
        return self._now().isoformat()

    def _path(self, record: PhoneRecord) -> Path:
        started = datetime.fromisoformat(record.started_at)
        return self._folder / f"{started:%Y%m%d-%H%M%S}-{record.call_id}.json"

    def _write(self, record: PhoneRecord) -> None:
        """The whole file at once: a reader sees the old record or the new one. A failure never stops the call."""
        path = self._path(record)
        partial = path.with_suffix(".part")
        try:
            self._folder.mkdir(parents=True, exist_ok=True)
            partial.write_text(json.dumps(asdict(record), indent=2), encoding="utf-8")
            for left in (3, 2, 1, 0):
                try:
                    os.replace(partial, path)
                    return
                except PermissionError:  # Windows: someone is reading the old one
                    if not left:
                        raise
                    time.sleep(0.02)
        except OSError as exc:
            logger.error(f"Phone record of call {record.call_id} not written ({type(exc).__name__})")

    @staticmethod
    def _read(path: Path) -> dict | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and "call_id" in data else None
