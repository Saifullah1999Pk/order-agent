"""Recording live calls for voiceregress, when ORDER_AGENT_RECORD_CALLS names a folder.

Each call gets a folder there (LiveKit's own conversation, the audio and what the call was started with) that
``voiceregress import`` turns into a call record, with no exporter of ours. voiceregress is not a dependency: install
it next to order-agent to record. A missing package or any recorder error is logged; the call goes on.
"""

from __future__ import annotations

import asyncio
import functools
import subprocess
from pathlib import Path
from typing import Any

from loguru import logger

from order_agent.config import Settings

ROOT = Path(__file__).resolve().parents[3]


def _record() -> Any:
    from voiceregress.adapters.livekit.recorder import record

    return record


@functools.cache
def _version() -> str | None:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                             timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


async def start_recording(ctx: Any, live: Any, call: Any, settings: Settings) -> None:
    """After ``session.start``: from here on, the call is recorded."""
    if settings.record_calls is None:
        return
    try:
        version = await asyncio.to_thread(_version)  # git can take seconds: not on the call's event loop
        folder = await _record()(ctx, live.session, settings.record_calls, agent_name="order-agent",
                                 agent_inputs=dict(getattr(call, "inputs", None) or {}), agent_version=version)
    except Exception as exc:  # an ImportError included: recording is never worth a failed call
        logger.warning(f"Not recording this call for voiceregress: {type(exc).__name__}: {exc}")
        return
    if folder is not None:
        logger.info(f"Recording the call for voiceregress in {folder}")
