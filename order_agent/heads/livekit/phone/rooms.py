"""Deleting a call's room: the only sure way to take a phone off the line (spec 012 FR-010)."""

from __future__ import annotations

import asyncio
from typing import Any

from livekit import api
from loguru import logger

DELETE_SECS = 5.0  # LiveKit has this long to answer one try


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
