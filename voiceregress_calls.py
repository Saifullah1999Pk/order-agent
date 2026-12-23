"""Scripted LiveKit calls recorded for voiceregress (voiceregress Milestone 3, T005: SC-001 and SC-002).

    uv run --with-editable ../voiceregress python voiceregress_calls.py [--break-recorder]

A script plays the restaurant in a browser call, with no microphone and no person: Kokoro speaks its lines into the
call's room, each once the agent has finished its turn (LiveKit's agent state goes from speaking back to listening).
With --break-recorder, the recorder's conversation file is swapped for a folder of the same name while the agent is
talking, so its next writes fail, and put back when the agent's turn is over: the call must go on, and the record must
say it is incomplete (SC-002).

Needs the test web app and test agent on this machine, both started with the same settings:

    ORDER_AGENT_LIVEKIT_NAME=order-agent-test  ORDER_AGENT_RECORD_CALLS=recordings/voiceregress-calls

so the call reaches only the test agent. One call uses a few minutes of LiveKit time, one recogniser connection and
free Gemini requests. When it has ended, the recording folder is read by voiceregress's own importer (no exporter of
ours), and checked. Exit 0 when every check passed, 1 when one failed, 2 when the call could not be made."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from order_agent.config import load_settings

RESTAURANT = "bundu_khan"
VOICE = "am_michael"  # not the agent's
LINES = [
    "Hello, Bundu Khan, how can I help you?",
    "Yes, we have that. What else would you like?",
    "Okay. What is the delivery address and your phone number?",
    "Got it. Your total is two thousand two hundred rupees, and delivery takes about forty five minutes.",
    "Yes, that is confirmed. Thank you, goodbye.",
]
BREAK_AT = 2  # the line after which the recorder is broken, while the agent answers it
OPENING_SECS = 20.0  # how long the agent may take to start its opening line
TURN_SECS = 40.0  # the most an agent's turn may take
END_SECS = 25.0  # how long the agent has to end the call after the last line
REPORT_SECS = 30.0  # how long the recorder has to finish after the call
EVENTS = "events.jsonl"
ASIDE = "events.jsonl.aside"


class Turns:
    """The agent's turns from its ``lk.agent.state``: a turn is over when it has spoken and then listens again."""

    def __init__(self) -> None:
        self.state = ""
        self.spoke = False
        self._changed = asyncio.Event()

    def update(self, state: str) -> None:
        self.state = state
        if state == "speaking":
            self.spoke = True
        self._changed.set()

    def start_turn(self) -> None:
        self.spoke = False

    async def _until(self, done: Callable[[], bool], timeout: float) -> bool:
        end = time.monotonic() + timeout
        while not done():
            left = end - time.monotonic()
            if left <= 0:
                return False
            self._changed.clear()
            try:
                await asyncio.wait_for(self._changed.wait(), left)
            except TimeoutError:
                return done()
        return True

    async def speaking(self, timeout: float) -> bool:
        return await self._until(lambda: self.state == "speaking", timeout)

    async def finished(self, timeout: float) -> bool:
        return await self._until(lambda: self.spoke and self.state == "listening", timeout)


def break_recorder(folder: Path) -> None:
    """The conversation file becomes a folder: the recorder's next writes to it fail."""
    os.replace(folder / EVENTS, folder / ASIDE)
    (folder / EVENTS).mkdir()


def mend_recorder(folder: Path) -> None:
    (folder / EVENTS).rmdir()
    os.replace(folder / ASIDE, folder / EVENTS)


def recording_of(root: Path, room: str) -> Path | None:
    """The recorder names a call's folder after its room."""
    found = sorted(p for p in root.glob(f"{room}-*") if p.is_dir())
    return found[-1] if found else None


def check_recording(folder: Path, broken: bool) -> list[str]:
    """What is wrong with a call's recording, read by voiceregress's importer."""
    from voiceregress.adapters.folder import RecordingSource
    from voiceregress.regression.modes import replay_modes
    from voiceregress.schema.calls import TurnEvent

    try:
        call = RecordingSource().load(folder)
    except Exception as exc:  # noqa: BLE001 - any failure to read it is the finding
        return [f"voiceregress cannot read the recording: {type(exc).__name__}: {exc}"]
    problems = []
    turns = [e for e in call.events if isinstance(e, TurnEvent)]
    if sum(1 for t in turns if t.speaker == "caller") < len(LINES) - 1:
        problems.append(f"only {sum(1 for t in turns if t.speaker == 'caller')} caller turns were recorded")
    if not any(t.speaker == "agent" for t in turns):
        problems.append("no agent turn was recorded")
    if missing := {mode: why for mode, why in replay_modes(call).items() if why is not None}:
        problems.append(f"cannot be replayed: {missing}")
    errors = [g for g in call.gaps if g.startswith("recorder error")]
    if broken and not errors:
        problems.append("the recorder was broken, but the record does not say so")
    if not broken and call.gaps:
        problems.append(f"known gaps on a clean call: {call.gaps}")
    return problems


def _http(base: str) -> Callable[..., tuple[int, Any]]:
    def request(method: str, path: str, body: dict | None = None) -> tuple[int, Any]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        call = urllib.request.Request(base + path, data, {"Content-Type": "application/json"}, method=method)
        try:
            with urllib.request.urlopen(call, timeout=30) as answer:
                return answer.status, json.load(answer)
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"{}")

    return request


async def _speak(source: Any, samples: Any, rate: int) -> None:
    from livekit import rtc

    pcm = (samples * 32767).clip(-32768, 32767).astype("int16")
    step = rate // 50  # 20 ms frames, sent in real time
    for i in range(0, len(pcm), step):
        chunk = pcm[i:i + step]
        if len(chunk) < step:
            chunk = __import__("numpy").pad(chunk, (0, step - len(chunk)))
        await source.capture_frame(rtc.AudioFrame(chunk.tobytes(), rate, 1, step))


async def call(app: str, record_root: Path, broken: bool, say: Callable[[str], None] = print) -> tuple[int, Path | None]:
    """Makes the call; returns (exit code so far, recording folder)."""
    from livekit import rtc

    from order_agent.heads.livekit.local_tts import load_kokoro

    request = _http(app)
    status, jobs = request("GET", "/api/livekit/jobs")
    job = next((j for j in jobs if RESTAURANT in j.get("defaults", {})), None) if status == 200 else None
    if job is None:
        say(f"the web app at {app} offers no job for {RESTAURANT} ({status})")
        return 2, None
    fields = {**job["defaults"][RESTAURANT], "deliver_by": "23:59"}
    status, joined = request("POST", "/api/livekit/join", {"job_id": job["job_id"], "choice_id": RESTAURANT,
                                                           "fields": fields})
    if status != 200:
        say(f"the call did not start ({status}): {joined.get('message', '')}")
        return 2, None
    kokoro = load_kokoro()
    voices = [kokoro.create(line, voice=VOICE) for line in LINES]
    rate = voices[0][1]
    room, turns, gone = rtc.Room(), Turns(), asyncio.Event()

    def watch(participant: Any) -> None:
        if participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
            turns.update(participant.attributes.get("lk.agent.state", ""))

    room.on("participant_attributes_changed", lambda changed, p: watch(p))
    room.on("participant_connected", watch)
    room.on("disconnected", lambda *_: gone.set())
    await room.connect(joined["url"], joined["token"])
    say(f"call {joined['call_id']} in room {joined['room']}")
    for p in room.remote_participants.values():
        watch(p)
    source = rtc.AudioSource(rate, 1)
    # the agent listens only to a microphone track
    await room.local_participant.publish_track(rtc.LocalAudioTrack.create_audio_track("restaurant", source),
                                               rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
    code, folder = 0, None
    try:
        # on a browser call the agent speaks first: let it finish (or not start) before the first line
        if await turns.speaking(OPENING_SECS):
            await turns.finished(TURN_SECS)
        for n, (line, (samples, _)) in enumerate(zip(LINES, voices, strict=True), 1):
            if gone.is_set():
                say(f"the call ended before line {n}")
                code = 1 if n < len(LINES) else code
                break
            turns.start_turn()
            say(f"restaurant: {line}")
            await _speak(source, samples, rate)
            if n == BREAK_AT and broken:
                folder = recording_of(record_root, joined["room"])
                if folder is None or not await turns.speaking(TURN_SECS):
                    say("could not break the recorder: no recording folder, or the agent did not answer")
                    code = 1
                else:
                    break_recorder(folder)
                    say("recorder broken while the agent talks")
                    await turns.finished(TURN_SECS)
                    mend_recorder(folder)
                    say("recorder's file put back")
                    continue
            if n < len(LINES) and not await turns.finished(TURN_SECS):
                say(f"the agent did not answer line {n} in {TURN_SECS:.0f} s")
                code = 1
                break
        await _within(gone.wait(), END_SECS)
    finally:
        await room.disconnect()
    return code, folder or recording_of(record_root, joined["room"])


async def _within(work: Awaitable[Any], secs: float) -> None:
    try:
        await asyncio.wait_for(work, secs)
    except TimeoutError:
        pass


def _finished(folder: Path) -> bool:
    try:
        return bool(json.loads((folder / "recording.json").read_text(encoding="utf-8")).get("finished"))
    except (OSError, ValueError):
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--break-recorder", action="store_true", help="break the recorder during the call (SC-002)")
    parser.add_argument("--app", default="http://localhost:7860", help="the test web app")
    args = parser.parse_args(argv)
    settings = load_settings()
    if settings.livekit_name != "order-agent-test":
        print("start this with ORDER_AGENT_LIVEKIT_NAME=order-agent-test, as the test web app and agent")
        return 2
    if settings.record_calls is None:
        print("start this with ORDER_AGENT_RECORD_CALLS set, as the test agent")
        return 2
    code, folder = asyncio.run(call(args.app, settings.record_calls, args.break_recorder))
    if folder is None:
        print("no recording folder was made")
        return max(code, 1)
    end = time.monotonic() + REPORT_SECS
    while not _finished(folder) and time.monotonic() < end:
        time.sleep(1.0)
    if (folder / ASIDE).exists():  # never leave a broken recording behind
        shutil.rmtree(folder / EVENTS, ignore_errors=True)
        os.replace(folder / ASIDE, folder / EVENTS)
    problems = check_recording(folder, args.break_recorder)
    print(f"recording: {folder}")
    for problem in problems:
        print(f"  FAIL {problem}")
    if not problems:
        print("  PASS recorded, imported by voiceregress, checked")
    return max(code, 1 if problems else 0)


if __name__ == "__main__":
    sys.exit(main())
