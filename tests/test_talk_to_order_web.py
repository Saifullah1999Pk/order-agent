"""The demo shop page, the widget's files and its join pass on the web app (spec 015 stages 1 and 2, FR-007, FR-015)."""

import json
import re
from datetime import datetime
from pathlib import Path

import jwt
from fastapi import FastAPI
from fastapi.testclient import TestClient

from livekit_web_fakes import TEST_KEY, TEST_SECRET, TEST_URL, FakeClock, FakeLiveKitApi, asgi
from order_agent.config import Settings
from order_agent.heads.livekit.cart import CALLER_PREFIX
from order_agent.heads.livekit.web import SHOP_DIR, JoinApi, LiveKitCalls, register_livekit
from order_agent.heads.shared.call_slot import CallSlot
from order_agent.jobs.registry import TALK_TO_ORDER, JobRegistry
from order_agent.model.vertical import list_verticals

ROOT = Path(__file__).resolve().parent.parent


def _noon() -> datetime:
    return datetime(2026, 12, 9, 12, 0)


def _client() -> TestClient:
    app = FastAPI()
    calls = LiveKitCalls(lambda: Settings(phones_path=Path("no-such-phones.yaml")),
                         JobRegistry(ROOT / "restaurants", ROOT / "verticals"), clock=_noon)
    register_livekit(app, calls=calls)
    return TestClient(app, follow_redirects=False)


def test_the_shop_page_is_served_for_a_known_shop():
    client = _client()
    page = client.get("/shop/demo_pizza")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert page.headers["cache-control"] == "no-cache"
    assert "/shop-files/shop.js" in page.text and "/shop-files/widget.js" in page.text
    assert client.get("/shop/nowhere").status_code == 404


def test_the_shops_files_and_nothing_else():
    client = _client()
    for name, kind in (("shop.js", "text/javascript"), ("widget.js", "text/javascript"), ("shop.css", "text/css")):
        response = client.get(f"/shop-files/{name}")
        assert response.status_code == 200 and response.headers["content-type"].startswith(kind), name
    assert client.get("/shop-files/../web.py").status_code == 404
    assert client.get("/shop-files/secrets.txt").status_code == 404


def test_the_shop_api_gives_the_shops_menu_and_its_own_prices():
    client = _client()
    shop = client.get("/api/shop/demo_pizza").json()
    expected = JobRegistry(ROOT / "restaurants", ROOT / "verticals").descriptor(TALK_TO_ORDER).page_data()["choices"][0]
    assert shop == expected and shop["id"] == "demo_pizza"
    assert client.get("/api/shop/nowhere").status_code == 404


def test_the_widget_holds_no_shop_text_and_no_key():
    """FR-007: the widget has no pizza-specific text or rules, and no secret keys."""
    widget = (SHOP_DIR / "widget.js").read_text(encoding="utf-8").lower()
    words = {"pizza", "rupee", "pkr"}
    for shop in list_verticals(ROOT / "verticals"):
        words |= {shop.id, shop.catalogue.name.lower(), *(i.name.lower() for i in shop.catalogue.items())}
    assert [w for w in sorted(words) if re.search(rf"\b{re.escape(w)}\b", widget)] == []
    for secret in ("api_key", "api_secret", "apikey", "secret", "gsk_", "aiza"):
        assert secret not in widget


# --- the join pass


class Rig:
    def __init__(self) -> None:
        settings = Settings(livekit_url=TEST_URL, livekit_api_key=TEST_KEY, livekit_api_secret=TEST_SECRET,
                            internal_token="unit-test-internal")
        self.lk = FakeLiveKitApi()
        self.calls = LiveKitCalls(lambda: settings, JobRegistry(ROOT / "restaurants", ROOT / "verticals"),
                                  slot=CallSlot(), api_factory=self.lk.factory, clock=_noon, sleep=FakeClock().sleep)

    async def join(self, body):
        return await asgi(JoinApi(self.calls), "POST", "/api/livekit/join", json.dumps(body).encode(),
                          {"content-type": "application/json"})


async def test_the_talk_to_order_pass_lets_the_page_answer_the_agent():
    rig = Rig()
    response = await rig.join({"job_id": TALK_TO_ORDER, "choice_id": "demo_pizza"})
    assert response.status == 200
    data = response.json()
    claims = jwt.decode(data["token"], TEST_SECRET, algorithms=["HS256"])
    assert claims["video"]["canPublishData"] is True
    assert claims["sub"] == CALLER_PREFIX + data["call_id"]  # the identity the agent's cart asks
    dispatch = json.loads(rig.lk.calls("create_dispatch")[0].metadata)
    assert (dispatch["job_id"], dispatch["choice_id"]) == (TALK_TO_ORDER, "demo_pizza")


async def test_an_unknown_shop_is_refused():
    response = await Rig().join({"job_id": TALK_TO_ORDER, "choice_id": "nowhere"})
    assert response.status == 400 and "unknown shop" in response.json()["message"]
