"""Live tests use the bot's real LLM (Gemini quota): skipped unless RUN_LIVE=1."""

import os

import pytest


def pytest_collection_modifyitems(config, items):
    if os.environ.get("RUN_LIVE") == "1":
        return
    skip = pytest.mark.skip(reason="live LLM test: set RUN_LIVE=1 to run (uses Gemini quota)")
    for item in items:
        if "tests/live" in item.nodeid.replace("\\", "/"):
            item.add_marker(skip)
