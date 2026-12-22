"""Fakes for the LiveKit web side's unit tests (spec 011): a fake LiveKit server API, a fake clock and a tiny ASGI
driver that runs an endpoint in the test's own event loop. No network."""

import asyncio
import json

from livekit import api

TEST_URL = "ws://localhost:7880"
TEST_KEY = "devkey"
TEST_SECRET = "unit-test-signing-key-0123456789abcdef"


class FakeLiveKitApi:
    """Stands in for livekit.api.LiveKitAPI: records each request in `log` (shared by every instance a factory
    hands out). `fail` maps a method name to the exception it raises; `participants` is what list_participants
    returns, by identity (one starting with "agent" is an agent participant; None: the room is gone, as LiveKit's
    not_found)."""

    def __init__(self) -> None:
        self.log: list[tuple] = []
        self.fail: dict[str, BaseException] = {}
        self.participants: list | None = []
        self.rooms: list[str] = []  # what list_rooms returns
        self.closed = 0
        self.room = _RoomService(self)
        self.agent_dispatch = _DispatchService(self)

    def factory(self, settings):
        self.log.append(("open", settings.livekit_url))
        return self

    async def aclose(self) -> None:
        self.closed += 1

    def _check(self, name: str) -> None:
        if name in self.fail:
            raise self.fail[name]

    def calls(self, name: str) -> list:
        return [entry[1] for entry in self.log if entry[0] == name]


class _RoomService:
    def __init__(self, fake: FakeLiveKitApi) -> None:
        self._fake = fake

    async def create_room(self, req: api.CreateRoomRequest):
        self._fake.log.append(("create_room", req))
        self._fake._check("create_room")
        return api.Room(name=req.name)

    async def delete_room(self, req: api.DeleteRoomRequest):
        self._fake.log.append(("delete_room", req))
        self._fake._check("delete_room")
        return api.DeleteRoomResponse()

    async def list_rooms(self, req: api.ListRoomsRequest):
        self._fake.log.append(("list_rooms", req))
        self._fake._check("list_rooms")
        return api.ListRoomsResponse(rooms=[api.Room(name=name) for name in self._fake.rooms])

    async def list_participants(self, req: api.ListParticipantsRequest):
        self._fake.log.append(("list_participants", req))
        self._fake._check("list_participants")
        if self._fake.participants is None:
            raise api.ServerError(api.ServerErrorCode.NOT_FOUND, "room not found", status=404)
        return api.ListParticipantsResponse(participants=[
            api.ParticipantInfo(identity=i, kind=api.ParticipantInfo.Kind.AGENT if i.startswith("agent")
                                else api.ParticipantInfo.Kind.SIP if i.startswith(("sip_", "staff", "phone"))
                                else api.ParticipantInfo.Kind.STANDARD)
            for i in self._fake.participants])


class _DispatchService:
    def __init__(self, fake: FakeLiveKitApi) -> None:
        self._fake = fake

    async def create_dispatch(self, req: api.CreateAgentDispatchRequest):
        self._fake.log.append(("create_dispatch", req))
        self._fake._check("create_dispatch")
        return api.AgentDispatch(id="AD_test", agent_name=req.agent_name, room=req.room, metadata=req.metadata)


async def settle(rounds: int = 20) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0)


class FakeClock:
    """sleep() waits until advance() moves the clock past its wake time."""

    def __init__(self) -> None:
        self.now = 0.0
        self._waiters: list[tuple[float, asyncio.Future]] = []

    async def sleep(self, secs: float) -> None:
        future = asyncio.get_running_loop().create_future()
        self._waiters.append((self.now + secs, future))
        await future

    async def advance(self, secs: float) -> None:
        target = self.now + secs
        while True:
            await settle(100)  # a call has several layers between two sleeps
            due = [w for w in self._waiters if w[0] <= target and not w[1].done()]
            if not due:
                break
            wake, future = min(due, key=lambda w: w[0])
            self._waiters.remove((wake, future))
            self.now = max(self.now, wake)
            future.set_result(None)
        self.now = target
        await settle()


class Response:
    def __init__(self, status: int, headers: dict, body: bytes) -> None:
        self.status = status
        self.headers = headers
        self.body = body

    def json(self):
        return json.loads(self.body)


async def asgi(app, method: str, path: str, body: bytes = b"", headers: dict | None = None,
               chunk: int | None = None, path_params: dict | None = None) -> Response:
    """Runs one HTTP request through an ASGI callable; the body may arrive in chunks."""
    raw_headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]
    scope = {"type": "http", "method": method, "path": path, "headers": raw_headers,
             "client": ("127.0.0.1", 50000), "path_params": path_params or {}}
    parts = [body[i:i + chunk] for i in range(0, len(body), chunk)] if chunk and body else [body]
    messages = [{"type": "http.request", "body": p, "more_body": i < len(parts) - 1} for i, p in enumerate(parts)]
    sent: list[dict] = []

    async def receive():
        if messages:
            return messages.pop(0)
        await asyncio.Event().wait()  # no disconnect during a test request

    async def send(message):
        sent.append(message)

    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    out = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return Response(start["status"], {k.decode(): v.decode() for k, v in start.get("headers", [])}, out)
