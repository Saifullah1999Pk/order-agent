"""A phone call's room: deleting it, the only sure way to take a phone off the line (spec 012 FR-010), and the call id of
an incoming call, whose room LiveKit names."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from livekit import api
from loguru import logger

from order_agent.config import Settings

DELETE_SECS = 5.0  # LiveKit has this long to answer one try
FREE_TRIES = 3


def incoming_room_prefix(settings: Settings) -> str:
    return f"{settings.livekit_name}-phone-in"


def incoming_call_id(room: str) -> str:
    """The same id in every process, from the room's name alone."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"order-agent-phone-in:{room}"))


async def delete_room(lk: Any, room: str) -> bool:
    """One try; True when LiveKit says the room is gone, also when there was none."""
    try:
        await asyncio.wait_for(lk.room.delete_room(api.DeleteRoomRequest(room=room)), DELETE_SECS)
        return True
    except api.ServerError as exc:
        if exc.code == api.ServerErrorCode.NOT_FOUND:
            return True
        logger.warning(f"Room not deleted ({exc.code})")
    except Exception as exc:
        logger.warning(f"Room not deleted ({type(exc).__name__})")
    return False


async def hang_up(settings: Settings, room: str, identity: str,
                  *, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
    """Takes one phone off the line, or stops its ringing, and leaves the others in the room. A few tries, as free_room."""
    lk = api.LiveKitAPI(settings.livekit_url, settings.livekit_api_key, settings.livekit_api_secret)
    try:
        for number in range(FREE_TRIES):
            if number:
                await sleep(1.0)
            try:
                await asyncio.wait_for(
                    lk.room.remove_participant(api.RoomParticipantIdentity(room=room, identity=identity)), DELETE_SECS)
                return
            except api.ServerError as exc:
                if exc.code == api.ServerErrorCode.NOT_FOUND:
                    return
                logger.warning(f"A phone was not hung up ({exc.code})")
            except Exception as exc:
                logger.warning(f"A phone was not hung up ({type(exc).__name__})")
    finally:
        await lk.aclose()


async def free_room(settings: Settings, room: str, *, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
    """The agent's end: nobody talks on this line any more, so no phone may stay in the room. A few tries; after that the
    web app, which holds the call's slot until the room is gone, goes on."""
    lk = api.LiveKitAPI(settings.livekit_url, settings.livekit_api_key, settings.livekit_api_secret)
    try:
        for number in range(FREE_TRIES):
            if number:
                await sleep(1.0)
            if await delete_room(lk, room):
                return
    finally:
        await lk.aclose()
