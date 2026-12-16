"""The order agent: a voice bot that phones a restaurant as the customer.

Entry shim for the Pipecat runner; the pipeline lives in order_agent/heads/voice/pipeline.py.

Run from the order-agent folder:
    PYTHONIOENCODING=utf-8 uv run python bot.py
Then open http://localhost:7860/ (the call page: pick a restaurant, press Call, you play the restaurant).
The developer client is still at http://localhost:7860/client/ (today's brief file).
"""

from order_agent.heads.livekit.web import close_left_open_records, register_livekit
from order_agent.heads.voice.call_slot import register_call_slot
from order_agent.heads.voice.page_routes import register_page
from order_agent.heads.voice.pipeline import bot, run_bot, transport_params

__all__ = ["bot", "run_bot", "transport_params"]


def serve(app=None, main=None) -> None:
    """Add our parts to the Pipecat runner's FastAPI app, then start the runner.

    The runner module is imported only here: importing it runs load_dotenv(override=True), which a plain
    `import bot` (tests) must not do."""
    if app is None or main is None:
        close_left_open_records()  # a real start: phone calls cut off by the last stop get a finished record
        from pipecat.runner import run

        app = app if app is not None else run.app
        main = main if main is not None else run.main
    register_call_slot(app)  # one call at a time: a second POST /start while a call runs gets 409 and the busy text
    register_page(app)  # the call page at / (before main(), so it wins over the runner's / redirect), /api/restaurants
    register_livekit(app)  # the LiveKit page at /livekit, its join pass and jobs, the agent's internal callbacks
    main()


if __name__ == "__main__":
    serve()
