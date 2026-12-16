"""Smoke tests of the LiveKit head on the local dev server (spec 011 T060, quickstart "Stage 1 gate B" 2-4).

Skipped unless RUN_LIVE=1 (tests/live/conftest.py): the agent's opening and replies spend a few Gemini requests.
Before running, start (from order-agent/, each in its own terminal):

    livekit-server.exe --dev                               # ws://localhost:7880, key devkey, secret secret
    uv run python bot.py                                   # the web app: join pass, slot, callbacks (port 7860)
    uv run python -m order_agent.heads.livekit dev         # the agent server

with LIVEKIT_URL set to ws://localhost:7880, LIVEKIT_API_KEY and LIVEKIT_API_SECRET to the dev keys (devkey, secret) and
ORDER_AGENT_INTERNAL_TOKEN set in .env, then:  RUN_LIVE=1 uv run pytest tests/live/test_livekit_devserver.py -q

The caller is a livekit.rtc participant (no browser). The caller's line is synthesised by Kokoro when the test runs
(no committed audio). ORDER_AGENT_WEB_URL overrides the web app's address (default http://localhost:7860).
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

import aiohttp
import pytest
from livekit import api, rtc

ROOT = Path(__file__).resolve().parent.parent.parent
WEB = os.environ.get("ORDER_AGENT_WEB_URL", "http://localhost:7860").rstrip("/")
BUSY_TEXT = "Someone is on a call right now, try again in a minute"
CALL = {"job_id": "restaurant_order", "choice_id": "bundu_khan",
        "fields": {"what": "BBQ for two", "budget_pkr": "2500", "avoid": [], "deliver_by": "23:59"}}
CALLER_LINE = "Hello, this is Bundu Khan restaurant. What would you like to order today?"
AGENT_JOIN_S = 30.0
SLOT_FREE_S = 90.0  # a call the agent is still ending (or a caller who never joined: 60 s) holds the slot


# --- the web app


async def _post(path: str, body: object) -> tuple[int, dict]:
    async with aiohttp.ClientSession() as http:
        async with http.post(f"{WEB}{path}", data=json.dumps(body),
                             headers={"Content-Type": "application/json"}) as r:
            text = await r.text()
            try:
                return r.status, json.loads(text)
            except ValueError:
                return r.status, {"text": text}


async def join(body: dict | None = None) -> tuple[int, dict]:
    return await _post("/api/livekit/join", body if body is not None else CALL)


async def slot_busy() -> bool:
    """Asks without taking the slot: a busy slot is refused before the body is read; an empty body is a 400."""
    status, _ = await join({})
    return status == 409


async def wait_slot(free: bool, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if (not await slot_busy()) == free:
            return True
        await asyncio.sleep(1.0)
    return False


# --- the caller


@dataclass
class Line:
    identity: str
    text: str
    final: bool


@dataclass
class Caller:
    """A livekit.rtc participant in the call's room: what it hears as transcription lines, and the agent."""

    room: rtc.Room = field(default_factory=rtc.Room)
    lines: list[Line] = field(default_factory=list)

    async def connect(self, join_pass: dict) -> None:
        def on_text(reader: rtc.TextStreamReader, identity: str) -> None:
            async def read() -> None:
                attributes = reader.info.attributes or {}
                text = await reader.read_all()
                self.lines.append(Line(identity, text, attributes.get("lk.transcription_final") == "true"))

            asyncio.ensure_future(read())

        self.room.register_text_stream_handler("lk.transcription", on_text)
        await self.room.connect(join_pass["url"], join_pass["token"])

    @property
    def me(self) -> str:
        return self.room.local_participant.identity

    def agent(self) -> rtc.RemoteParticipant | None:
        return next((p for p in self.room.remote_participants.values()
                     if p.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT), None)

    async def wait_agent(self, timeout: float = AGENT_JOIN_S) -> rtc.RemoteParticipant | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if (found := self.agent()) is not None:
                return found
            await asyncio.sleep(0.2)
        return None

    async def wait_line(self, mine: bool, timeout: float, start: int = 0) -> Line | None:
        """The first final, non-empty transcription line after ``start`` from the caller (mine) or the agent."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for line in self.lines[start:]:
                if line.final and line.text.strip() and (line.identity == self.me) == mine:
                    return line
            await asyncio.sleep(0.2)
        return None

    async def say(self, text: str) -> None:
        """Publishes ``text`` spoken by Kokoro (synthesised now), then a second of silence."""
        import numpy as np

        from order_agent.heads.livekit.local_tts import SAMPLE_RATE, load_kokoro

        samples, rate = await asyncio.to_thread(lambda: load_kokoro().create(text, voice="af_heart", lang="en-us"))
        pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16)
        pcm = np.concatenate([pcm, np.zeros(rate, dtype=np.int16)])
        source = rtc.AudioSource(rate, 1)
        track = rtc.LocalAudioTrack.create_audio_track("caller-mic", source)
        await self.room.local_participant.publish_track(
            track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
        step = rate // 100  # 10 ms frames
        for i in range(0, len(pcm) - step + 1, step):
            chunk = pcm[i:i + step]
            await source.capture_frame(rtc.AudioFrame(chunk.tobytes(), rate, 1, step))
        await source.wait_for_playout()
        assert rate == SAMPLE_RATE

    async def leave(self) -> None:
        await self.room.disconnect()


@pytest.fixture
async def callers():
    """Callers made by a test; each is disconnected afterwards, and the slot must be free before the next test."""
    assert await wait_slot(free=True, timeout=SLOT_FREE_S), "a call still holds the slot before the test"
    made: list[Caller] = []

    def make() -> Caller:
        made.append(Caller())
        return made[-1]

    yield make
    for caller in made:
        try:
            await caller.leave()
        except Exception:  # noqa: BLE001 - already gone
            pass


async def _call(make) -> tuple[Caller, dict]:
    status, data = await join()
    assert status == 200, data
    caller = make()
    await caller.connect(data)
    return caller, data


def _reports_since(started: float) -> list[Path]:
    reports_dir = Path(os.environ.get("ORDER_REPORTS_DIR") or ROOT / "reports")
    if not reports_dir.is_absolute():
        reports_dir = ROOT / reports_dir
    return sorted((p for p in reports_dir.glob("[0-9]*-[0-9]*.json") if p.stat().st_mtime >= started),
                  key=lambda p: p.stat().st_mtime)


# --- the tests


async def test_agent_joins_and_opens_call(callers):
    caller, _ = await _call(callers)
    assert await caller.wait_agent() is not None, "the agent did not join the room"
    opening = await caller.wait_line(mine=False, timeout=30)  # nobody speaks: the agent opens after 3 s
    assert opening is not None, "the agent did not open the call"
    assert opening.text.strip()  # the first line may be a short "Hello!" on its own


async def test_caller_audio_is_transcribed(callers):
    caller, _ = await _call(callers)
    assert await caller.wait_agent() is not None
    assert await caller.wait_line(mine=False, timeout=30) is not None  # let the opening finish first
    start = len(caller.lines)
    await caller.say(CALLER_LINE)
    heard = await caller.wait_line(mine=True, timeout=30, start=start)
    assert heard is not None, "the caller's speech was not transcribed"
    assert "order" in heard.text.lower(), heard.text


async def test_disconnect_writes_call_dropped_and_frees_slot(callers):
    started = time.time() - 1
    caller, _ = await _call(callers)
    assert await caller.wait_agent() is not None
    await caller.wait_line(mine=False, timeout=30)
    await caller.leave()
    assert await wait_slot(free=True, timeout=30), "the slot stayed busy after the caller left"
    reports = _reports_since(started)
    assert reports, "no report was written"
    assert json.loads(reports[-1].read_text(encoding="utf-8"))["outcome"] == "call_dropped"


async def test_second_join_is_busy(callers):
    caller, _ = await _call(callers)
    status, data = await join()
    assert (status, data.get("error"), data.get("message")) == (409, "busy", BUSY_TEXT)
    status, data = await _post("/start", {"body": {}})  # the Pipecat page's Call shares the slot
    assert status == 409 and BUSY_TEXT in json.dumps(data)
    assert await caller.wait_agent() is not None  # the first call goes on


async def test_agent_down_frees_slot_after_20s():
    """The web app's reservation against the real dev server with no agent for the dispatch: after 20 s without a
    call-start the slot is free again and the room deleted (quickstart gate B 4, with the agent running for the
    other tests: the dispatch goes to an agent name nobody serves)."""
    from order_agent.config import load_settings
    from order_agent.heads.livekit import web
    from order_agent.heads.shared.call_slot import CallSlot
    from order_agent.jobs.registry import JobRegistry

    settings = load_settings()
    slot = CallSlot()
    calls = web.LiveKitCalls(lambda: settings, JobRegistry(ROOT / "restaurants"), slot=slot)
    real = web.AGENT_NAME
    web.AGENT_NAME = "order-agent-down"
    try:
        join_pass = await calls.join(json.dumps(CALL).encode("utf-8"))
    finally:
        web.AGENT_NAME = real
    assert slot.busy
    await asyncio.sleep(web.RESERVE_SECS + 3)
    assert not slot.busy and calls.reservation is None
    lk = web.livekit_api(settings)
    try:
        rooms = await lk.room.list_rooms(api.ListRoomsRequest(names=[join_pass.room]))
    finally:
        await lk.aclose()
    assert not rooms.rooms, "the room was not deleted"


async def test_reused_pass_after_call_gets_no_agent(callers):
    caller, join_pass = await _call(callers)
    assert await caller.wait_agent() is not None
    await caller.leave()
    assert await wait_slot(free=True, timeout=30)
    again = callers()
    try:
        await again.connect(join_pass)  # the same pass, still inside its 60 s
    except rtc.ConnectError:
        pass  # the server refused the room outright: no agent either
    else:
        assert await again.wait_agent(timeout=10) is None, "an agent joined a room nobody asked for"
    assert not await slot_busy()
