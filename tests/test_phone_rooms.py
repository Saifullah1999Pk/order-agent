"""Deleting a phone call's room (spec 012 review I1, I2)."""

from types import SimpleNamespace

from livekit import api

from livekit_web_fakes import FakeLiveKitApi
from order_agent.config import Settings
from order_agent.heads.livekit.phone import rooms
from order_agent.heads.livekit.phone.rooms import incoming_call_id, incoming_room_prefix


async def test_gone_is_gone_also_when_there_was_no_room():
    lk = FakeLiveKitApi()
    assert await rooms.delete_room(lk, "r") is True
    lk.fail["delete_room"] = api.ServerError(api.ServerErrorCode.NOT_FOUND, "", status=404)
    assert await rooms.delete_room(lk, "r") is True
    for error in (OSError("down"), api.ServerError(api.ServerErrorCode.UNAVAILABLE, "", status=503)):
        lk.fail["delete_room"] = error
        assert await rooms.delete_room(lk, "r") is False


async def test_the_agent_tries_a_few_times(monkeypatch):
    lk, slept = FakeLiveKitApi(), []
    lk.fail["delete_room"] = OSError("down")

    async def sleep(secs):
        slept.append(secs)
        if len(slept) == 2:
            lk.fail.clear()

    monkeypatch.setattr(rooms.api, "LiveKitAPI", lambda *_a, **_k: lk)
    await rooms.free_room(type("S", (), {"livekit_url": "", "livekit_api_key": "", "livekit_api_secret": ""}), "r",
                          sleep=sleep)
    assert len(lk.calls("delete_room")) == 3 and lk.closed == 1


def test_an_incoming_call_is_known_by_its_room_without_naming_it():
    """The agent's two processes and the web app all get the same id from the room, and records never hold its name."""
    settings = Settings(livekit_name="order-agent-test")
    room = f"{incoming_room_prefix(settings)}_helpline_abc123"
    assert incoming_call_id(room) == incoming_call_id(room) != incoming_call_id(room + "4")
    assert len(incoming_call_id(room)) == 36 and "helpline" not in incoming_call_id(room)
    assert incoming_room_prefix(Settings()) != incoming_room_prefix(settings)


async def test_one_phone_is_hung_up_for_sure(monkeypatch):
    """Review I3: with retries, as a room is deleted; a phone that is not there is hung up already."""
    results = [OSError("down"), api.ServerError(api.ServerErrorCode.UNAVAILABLE, "", status=503), None]
    asked, slept = [], []

    async def remove_participant(request):
        asked.append((request.room, request.identity))
        if (result := results.pop(0)) is not None:
            raise result

    async def aclose():
        pass

    async def sleep(secs):
        slept.append(secs)

    lk = SimpleNamespace(room=SimpleNamespace(remove_participant=remove_participant), aclose=aclose)
    monkeypatch.setattr(rooms.api, "LiveKitAPI", lambda *_args: lk)
    await rooms.hang_up(Settings(), "r", "staff", sleep=sleep)
    assert asked == [("r", "staff")] * 3 and len(slept) == 2
    results[:] = [api.ServerError(api.ServerErrorCode.NOT_FOUND, "", status=404)]
    await rooms.hang_up(Settings(), "r", "staff", sleep=sleep)
    assert len(asked) == 4
