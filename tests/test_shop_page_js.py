"""The demo shop page's own cart code (shop.js) by node: what it adds, prices and refuses (spec 015 FR-005, FR-006,
FR-019). Skipped where node is not installed."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from order_agent.jobs.registry import _shop_choice
from order_agent.model.vertical import load_vertical

NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_shop_page_adds_prices_and_refuses_orders_as_its_cart_should(tmp_path):
    menu = tmp_path / "shop.json"
    menu.write_text(json.dumps(_shop_choice(load_vertical(Path("verticals/pizza")))), encoding="utf-8")
    run = subprocess.run([NODE, "tests/js/shop_check.mjs", "order_agent/heads/livekit/page/shop/shop.js", str(menu)],
                         capture_output=True, text=True, timeout=60, check=False)
    assert run.returncode == 0, run.stdout + run.stderr
