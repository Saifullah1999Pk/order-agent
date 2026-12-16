"""Sets up or removes the line customers phone (spec 012 US3):

    uv run python -m order_agent.heads.livekit.phone setup-line [--choice bundu_khan]
    uv run python -m order_agent.heads.livekit.phone remove-line

The line's name, user and password come from ORDER_AGENT_LINE_NAME, _USER and _PASSWORD, and it belongs to the agent named
in ORDER_AGENT_LIVEKIT_NAME. Run setup-line again after changing any of them. The password is never shown."""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Callable
from typing import Any

from livekit import api

from order_agent.config import Settings, load_settings
from order_agent.heads.livekit.phone.line import LineError, remove_line, setup_line
from order_agent.heads.livekit.phone.results import failure_detail
from order_agent.heads.livekit.web import check_phone_in


def _api(settings: Settings) -> Any:
    return api.LiveKitAPI(settings.livekit_url, settings.livekit_api_key, settings.livekit_api_secret)


async def _run(args: argparse.Namespace, settings: Settings, api_factory: Callable[[Settings], Any]) -> str:
    if not settings.livekit_configured:
        raise LineError("LiveKit is not configured (LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET)")
    lk = api_factory(settings)
    try:
        if args.command == "remove-line":
            removed = await remove_line(lk, settings)
            return (f"The phone line of {settings.livekit_name} is removed" if removed
                    else f"{settings.livekit_name} had no phone line")
        try:
            check_phone_in(args.job, args.choice)
        except ValueError as exc:
            raise LineError(f"Nothing was set up: {exc}") from None
        await setup_line(lk, settings, args.job, args.choice)
        return (f"Calls to {settings.line_name} at the LiveKit project's SIP address now reach {settings.livekit_name} "
                f"({args.job}, {args.choice}). A new line needs a few seconds to work.")
    finally:
        await lk.aclose()


def main(argv: list[str] | None = None, *, settings: Settings | None = None,
         api_factory: Callable[[Settings], Any] = _api) -> int:
    parser = argparse.ArgumentParser(prog="phone", description="The phone line customers call")
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("setup-line", help="make the line, or change it to the current settings")
    setup.add_argument("--job", default="help_line", help="the job that takes the calls")
    setup.add_argument("--choice", default="bundu_khan", help="whose help line it is: a file name in restaurants/")
    commands.add_parser("remove-line", help="remove the line")
    args = parser.parse_args(argv)
    try:
        print(asyncio.run(_run(args, settings or load_settings(), api_factory)))
        return 0
    except LineError as exc:
        print(exc, file=sys.stderr)
    except Exception as exc:  # LiveKit's own message may repeat what it was sent
        print(f"LiveKit did not do it ({failure_detail(exc)})", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
