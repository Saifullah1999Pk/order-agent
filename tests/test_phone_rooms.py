"""Deleting a phone call's room (spec 012 review I1, I2)."""

from livekit import api

from livekit_web_fakes import FakeLiveKitApi
from order_agent.heads.livekit.phone import rooms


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
