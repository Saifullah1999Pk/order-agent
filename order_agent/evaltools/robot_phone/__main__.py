"""Runs the robot phone, on a machine with a public address, only while a test runs:

    uv run python -m order_agent.evaltools.robot_phone --public-ip 203.0.113.5 --voices voices --log robot.jsonl

It needs two UDP ports open: --port for SIP (5070) and --media-port for the sound (5080). It stops by itself after
--minutes. Make the voices first, with `uv run python phone_tests.py voices` (README, "Phone calls")."""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from order_agent.evaltools.robot_phone.phone import RobotPhone
from order_agent.evaltools.robot_phone.scripts import CASES


def arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="robot_phone", description="A scripted test phone for the phone calls")
    parser.add_argument("--public-ip", required=True, help="the address callers reach this machine at")
    parser.add_argument("--port", type=int, default=5070, help="UDP port for SIP")
    parser.add_argument("--media-port", type=int, default=5080, help="UDP port for the sound")
    parser.add_argument("--user", default="robot", help="calls to <user>-<case> are answered, all others ignored")
    parser.add_argument("--voices", type=Path, default=Path("voices"), help="the folder phone_tests.py voices made")
    parser.add_argument("--log", type=Path, default=Path("robot.jsonl"), help="one JSON line per call is added to it")
    parser.add_argument("--minutes", type=float, default=90.0, help="stop after this long")
    parser.add_argument("--keep-sound", type=Path, help="a folder: save what was heard on each call")
    return parser.parse_args(argv)


async def run(args: argparse.Namespace) -> None:
    phone = RobotPhone(public_ip=args.public_ip, port=args.port, media_port=args.media_port, user=args.user,
                       voices=args.voices, log=args.log, keep_sound=args.keep_sound)
    await phone.start()
    print(f"Robot phone ready, cases: {', '.join(CASES)}", flush=True)
    try:
        await asyncio.sleep(args.minutes * 60)
    finally:
        await phone.stop()


def main() -> None:
    try:
        asyncio.run(run(arguments()))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
