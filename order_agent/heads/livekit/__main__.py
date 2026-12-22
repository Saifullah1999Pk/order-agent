"""Run the LiveKit agent server: `uv run python -m order_agent.heads.livekit dev|start|download-files`."""

from order_agent.heads.livekit import server


def main() -> None:
    server.run()


if __name__ == "__main__":
    main()
