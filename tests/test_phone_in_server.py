"""A customer phones the help line: the agent server's side (spec 012 T021, FR-008, FR-010). Fakes only."""

import asyncio
import json
import math
from types import SimpleNamespace

import pytest
from loguru import logger

from livekit_web_fakes import FakeClock, settle
from order_agent.config import Settings
from order_agent.heads.livekit.phone.rooms import incoming_call_id
from order_agent.heads.livekit.server import CallServer, SpareProcess, build_server
from order_agent.jobs.help_line.job import HelpLineJob
from order_agent.jobs.registry import JobRegistry
from test_livekit_server import NOW, RESTAURANTS, FakeCallbacks, FakeCtx, FakeRequest

ROOM = "order-agent-phone-in_helpline_abc"
CALL = incoming_call_id(ROOM)
METADATA = json.dumps({"phone_in": "help_line", "choice_id": "bundu_khan"})


class Callbacks(FakeCallbacks):
    phone_in_status, alive_status = 200, 200

    async def phone_in(self, room, job_id, choice_id):
        self.log.append(("phone_in", room, job_id, choice_id))
        return self.phone_in_status

    async def phone_status(self, call_id, room, status, *, attempt=0, result="", detail=""):
        assert (call_id, room) == (CALL, ROOM)
        if status == "alive":
            return self.alive_status
        self.log.append(("status", status, attempt, result, detail))
        return 200


class FakeLine:
    handed_over = False

    def __init__(self, log) -> None:
        self.log, self.identity, self.answer_error, self.connects = log, "sip_1234", None, True

    async def caller(self):
        return self.identity

    async def answer(self, call, note, identity, answered):
        self.log.append(("answer", call, identity))
        self.note = note
        if self.answer_error is not None:
            raise self.answer_error
        if self.connects:
            answered()
            await asyncio.sleep(0)

    async def release(self):
        self.log.append(("release",))


class Rig:
    def __init__(self, tmp_path) -> None:
        self.callbacks = Callbacks()
        self.log = self.callbacks.log
        self.line, self.clock = FakeLine(self.log), FakeClock()
        self.open_error = None

        async def open_line(ctx, settings):
            self.log.append(("open",))
            if self.open_error is not None:
                raise self.open_error
            return self.line

        async def free_room(_settings, room):
            self.log.append(("free_room", room))

        async def no_browser_session(*_args):
            raise AssertionError("a phone call must not start the browser session")

        self.server = CallServer(Settings(reports_dir=tmp_path / "reports",
                                          phones_path=tmp_path / "phones.yaml"), registry=JobRegistry(RESTAURANTS),
                                 callbacks=self.callbacks, start_session=no_browser_session, open_line=open_line,
                                 free_room=free_room, clock=lambda: NOW, sleep=self.clock.sleep)
        self.ctx = FakeCtx(METADATA, room=ROOM)

    async def offer(self, metadata=METADATA):
        await self.server.on_request(FakeRequest(metadata, room=ROOM, log=self.log))

    def steps(self) -> list[str]:
        return [e[1] if e[0] == "status" else e[0] for e in self.log]


async def test_a_free_line_accepts_the_call_without_a_call_start(tmp_path):
    rig = Rig(tmp_path)
    await rig.offer()
    assert rig.log[0] == ("phone_in", ROOM, "help_line", "bundu_khan") and rig.steps() == ["phone_in", "accept"]


async def test_busy_the_room_is_deleted_while_it_rings(tmp_path):
    """That gives the caller 486 (research R3). No job process is started for it, so it takes no time."""
    rig = Rig(tmp_path)
    rig.callbacks.phone_in_status = 409
    await rig.offer()
    assert rig.steps() == ["phone_in", "free_room", "reject"] and rig.log[1] == ("free_room", ROOM)


@pytest.mark.parametrize("status", [None, 400, 403])
async def test_no_clear_answer_from_the_web_app_also_hangs_up(tmp_path, status):
    rig = Rig(tmp_path)
    rig.callbacks.phone_in_status = status
    await rig.offer()
    assert rig.steps()[:3] == ["phone_in", "free_room", "reject"]
    assert rig.log[-1] == ("call_end", CALL, ROOM, "no_report", "")  # it may have given us the slot


@pytest.mark.parametrize("metadata", [json.dumps({"phone_in": "help_line", "choice_id": "nope"}),
                                      json.dumps({"phone_in": "nope"}), json.dumps({"phone_in": 5})])
async def test_a_line_set_up_wrongly_does_not_ring_for_ever(tmp_path, metadata):
    rig = Rig(tmp_path)
    await rig.offer(metadata)
    assert rig.steps() == ["free_room", "reject"]


async def test_a_failed_accept_frees_the_slot(tmp_path):
    rig = Rig(tmp_path)
    request = FakeRequest(METADATA, room=ROOM, log=rig.log)
    request.accept_error = RuntimeError("gone")
    await rig.server.on_request(request)
    assert rig.log[-1] == ("call_end", CALL, ROOM, "no_report", "")


async def test_the_call_is_answered_once_everything_is_ready(tmp_path):
    rig = Rig(tmp_path)
    await rig.server.entrypoint(rig.ctx)
    assert rig.steps() == ["open", "answer", "answered"]  # open: the models are loaded, then the room is joined
    call, identity = rig.log[1][1:]
    assert isinstance(call.job, HelpLineJob) and identity == "sip_1234"
    assert call.job.opening is not None and call.job.opening.wait_secs == 0  # on the phone the agent greets first
    assert rig.log[-1][2] == 1 and rig.ctx.shutdowns == []
    await rig.ctx.run_shutdown()
    assert rig.log[-2] == ("release",)
    assert rig.log[-1][:4] == ("call_end", CALL, ROOM, "call_dropped") and rig.log[-1][4].endswith(".json")


async def test_a_caller_who_gave_up_gets_no_conversation_and_no_report(tmp_path):
    rig = Rig(tmp_path)
    rig.line.identity = None
    await rig.server.entrypoint(rig.ctx)
    assert rig.steps() == ["open"] and rig.ctx.shutdowns
    await rig.ctx.run_shutdown()
    assert rig.log[-2] == ("status", "finished", 1, "no_answer", "")
    assert rig.log[-1] == ("call_end", CALL, ROOM, "no_report", "")
    assert not (tmp_path / "reports").exists()


async def test_a_caller_who_leaves_before_being_connected_was_not_answered(tmp_path):
    """Review M1: the job ends while the phone is being picked up, wherever the entrypoint is at that moment."""
    rig = Rig(tmp_path)
    rig.line.connects = False
    await rig.server.entrypoint(rig.ctx)
    await rig.ctx.run_shutdown()
    assert rig.log[-3:] == [("release",), ("status", "finished", 1, "no_answer", ""),
                            ("call_end", CALL, ROOM, "no_report", "")]
    assert not (tmp_path / "reports").exists()


async def test_faults_hang_up(tmp_path):
    rig = Rig(tmp_path)
    rig.open_error = RuntimeError("no model")
    await rig.server.entrypoint(rig.ctx)
    assert rig.log[-1] == ("status", "finished", 1, "fault", "") and rig.ctx.shutdowns
    await rig.ctx.run_shutdown()
    assert rig.log[-2] == ("free_room", ROOM)
    rig = Rig(tmp_path)
    rig.line.answer_error = RuntimeError("no session")
    await rig.server.entrypoint(rig.ctx)
    assert rig.log[-1] == ("status", "finished", 1, "fault", "") and rig.ctx.shutdowns


async def test_the_agent_checks_in_and_a_409_hangs_up(tmp_path):
    rig = Rig(tmp_path)
    await rig.server.entrypoint(rig.ctx)
    await rig.clock.advance(30)
    assert rig.ctx.shutdowns == []
    rig.callbacks.alive_status = 409
    await rig.clock.advance(10)
    assert len(rig.ctx.shutdowns) == 1
    await settle()


def test_a_busy_machine_is_still_offered_calls():
    """LiveKit offers no job to an agent over its load limit, and speech recognition may reach it: a second caller would
    ring until they give up instead of hearing busy. The one-call slot is what limits the work."""
    server = build_server(Settings(livekit_url="ws://x", livekit_api_key="k", livekit_api_secret="s" * 32))
    assert math.isinf(server._load_threshold)


async def test_livekit_is_told_of_no_load():
    """Review I2: LiveKit's own side passes over an agent that reports more than 70%, whatever the agent's limit."""
    server = build_server(Settings(livekit_url="ws://x", livekit_api_key="k", livekit_api_secret="s" * 32))
    assert await server._invoke_load_fnc() == 0.0


async def test_the_spare_process_waits_until_the_call_has_started():
    """It loads the speech models for the next call, which takes the processor the greeting needs."""
    clock, targets = FakeClock(), []
    pool = SimpleNamespace(set_target_idle_processes=targets.append)
    spare = SpareProcess(SimpleNamespace(_proc_pool=pool), sleep=clock.sleep)
    spare.hold()
    await clock.advance(10)
    assert targets == [0]
    spare.hold()  # another call
    await clock.advance(15)
    assert targets == [0, 0]
    await clock.advance(10)
    assert targets == [0, 0, 1]
    SpareProcess(SimpleNamespace(), sleep=clock.sleep).hold()  # a later SDK without it: nothing happens


async def test_an_accepted_call_holds_the_spare_process(tmp_path):
    rig = Rig(tmp_path)
    rig.server.accepted = lambda: rig.log.append(("hold",))
    await rig.offer()
    assert rig.steps() == ["phone_in", "hold", "accept"]
    rig.callbacks.phone_in_status = 409
    await rig.offer()
    assert rig.steps().count("hold") == 1


async def test_the_callback_asks_with_the_room_and_the_job():
    from order_agent.heads.livekit.callbacks import WebAppCallbacks

    sent = []

    async def post(url, _headers, body, _timeout):
        sent.append((url, body))
        return 409

    callbacks = WebAppCallbacks("http://app", "token", post=post)
    assert await callbacks.phone_in(ROOM, "help_line", "bundu_khan") == 409
    assert sent == [("http://app/internal/livekit/phone-in",
                     {"room": ROOM, "job_id": "help_line", "choice_id": "bundu_khan"})]


async def test_the_agents_own_requests_hold_it(monkeypatch, tmp_path):
    from order_agent.heads.livekit import server

    rig, held = Rig(tmp_path), []
    monkeypatch.setattr(server, "_SERVER", rig.server)
    monkeypatch.setattr(server, "_SPARE", SimpleNamespace(hold=lambda: held.append(True)))
    await server.on_request(FakeRequest(METADATA, room=ROOM, log=rig.log))
    assert held == [True]


# --- handing over to a person (T026)

PHONES = """phones:
  - {id: robot, name: A restaurant, to: "sip:robot@203.0.113.5", purpose: restaurant}
  - {id: desk, name: Front desk, to: "sip:desk@203.0.113.6", purpose: staff}
  - {id: boss, name: Manager, to: "sip:boss@203.0.113.6", purpose: staff}
"""


def _tools(rig) -> list[str]:
    return [spec.name for spec in rig.log[1][1].job.tool_specs()]


@pytest.mark.parametrize("phones, offered", [
    (PHONES, True), (PHONES.split("  - {id: desk")[0], False), ("phones: 1", False), (None, False),
    ('phones:\n  - {id: desk, name: Front desk, to: "tel:+15550100123", purpose: staff}\n', False)])
async def test_a_person_is_offered_only_when_a_staff_phone_can_be_rung(tmp_path, phones, offered):
    rig = Rig(tmp_path)
    if phones is not None:
        (tmp_path / "phones.yaml").write_text(phones, encoding="utf-8")
    await rig.server.entrypoint(rig.ctx)
    assert ("hand_over" in _tools(rig)) is offered


async def test_the_first_staff_phone_is_rung_and_the_call_ends_as_handed_over(tmp_path):
    rig = Rig(tmp_path)
    (tmp_path / "phones.yaml").write_text(PHONES, encoding="utf-8")

    async def hand_over(staff, words, post):
        rig.log.append(("ring", staff.id, words.introduction))
        assert await post("handed_over", attempt=1, result="answered") == 200
        return True

    rig.line.hand_over = hand_over
    await rig.server.entrypoint(rig.ctx)
    call = rig.log[1][1]
    outcome = await call.perform("hand_over", {})
    assert outcome.ended and "desk" not in outcome.message and "203" not in outcome.message  # nor to the LLM
    assert ("ring", "desk", rig.log[-2][2]) == rig.log[-2] and rig.log[-1][1] == "handed_over"
    await rig.ctx.run_shutdown()
    assert rig.log[-1][:4] == ("call_end", CALL, ROOM, "handed_over")


def test_the_browser_call_has_no_such_tool():
    registry = JobRegistry(RESTAURANTS)
    server = CallServer(Settings(), registry=registry, callbacks=Callbacks())
    call = server._new_call(registry.parse_request({"job_id": "help_line", "choice_id": "bundu_khan"}, None))
    assert "hand_over" not in [spec.name for spec in call.job.tool_specs()]


@pytest.mark.parametrize("pool", [SimpleNamespace(), SimpleNamespace(set_target_idle_processes=lambda: None)])
async def test_another_sdk_without_the_private_method_stops_no_call(pool):
    """Review M2: it is said once in the log, and the spare process just starts at once."""
    clock, lines = FakeClock(), []
    spare = SpareProcess(SimpleNamespace(_proc_pool=pool), sleep=clock.sleep)
    sink = logger.add(lines.append, level="WARNING")
    try:
        for _ in range(3):
            spare.hold()
            await clock.advance(30)
    finally:
        logger.remove(sink)
    assert len(lines) == 1


async def test_a_browser_call_does_not_hold_the_spare_process(tmp_path):
    """Review M3."""
    from test_livekit_server import _metadata

    rig = Rig(tmp_path)
    rig.server.accepted = lambda: rig.log.append(("hold",))
    await rig.server.on_request(FakeRequest(_metadata(), log=rig.log))
    assert "hold" not in rig.steps() and "accept" in rig.steps()
    await rig.server.on_request(FakeRequest(_metadata(phone_id="robot"), log=rig.log))
    assert "hold" in rig.steps()


async def test_the_agent_says_that_it_handed_the_call_over_also_without_a_report(tmp_path, monkeypatch):
    """The web app would otherwise take its call-end for the end of the call (review M4)."""
    rig = Rig(tmp_path)
    rig.line.handed_over = True
    await rig.server.entrypoint(rig.ctx)

    async def fails():
        raise OSError("disk full")

    monkeypatch.setattr(rig.log[1][1], "drop", fails)
    await rig.ctx.run_shutdown()
    assert rig.log[-1] == ("call_end", CALL, ROOM, "handed_over", "")
