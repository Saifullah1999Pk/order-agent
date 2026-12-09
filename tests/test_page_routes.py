"""The call page at / (Task 8): the page, its static files and GET /api/restaurants on the runner's app."""

import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.testclient import TestClient

from order_agent.heads.voice.call_slot import BUSY_TEXT
from order_agent.heads.voice.page_routes import PAGE_DIR, register_page

ROOT = Path(__file__).resolve().parent.parent
RESTAURANTS = ROOT / "restaurants"
SAMPLE_LABEL = "Sample menu, not the restaurant's real menu or prices"
MENU_HEADING = "For the person playing the restaurant"
RESTAURANT_KEYS = {
    "id", "name", "cuisine", "sample", "menu", "delivery_fee_pkr", "tax_pkr", "minimum_order_pkr",
    "delivery_minutes", "goal",
}


def _runner_like_app(restaurants_dir: Path = RESTAURANTS) -> FastAPI:
    """Our parts registered first (bot.serve), then what the runner's main() adds: /client and a / redirect."""
    app = FastAPI()
    register_page(app, restaurants_dir=restaurants_dir)

    @app.get("/client/")
    async def dev_client():
        return {"dev": "client"}

    @app.get("/", include_in_schema=False)
    async def root_redirect():
        return RedirectResponse(url="/client/")

    return app


def _client(restaurants_dir: Path = RESTAURANTS) -> TestClient:
    return TestClient(_runner_like_app(restaurants_dir), follow_redirects=False)


def _app_js() -> str:
    return (PAGE_DIR / "app.js").read_text(encoding="utf-8")


def test_root_serves_page():
    client = _client()
    page = client.get("/")
    assert page.status_code == 200  # not the runner's redirect: ours is registered first
    assert page.headers["content-type"].startswith("text/html")
    assert page.headers["x-content-type-options"] == "nosniff"
    assert "/page/app.js" in page.text and "/page/style.css" in page.text

    script = client.get("/page/app.js")
    assert script.status_code == 200
    assert script.headers["content-type"].startswith("text/javascript")
    style = client.get("/page/style.css")
    assert style.status_code == 200 and style.headers["content-type"].startswith("text/css")

    served = page.text + script.text
    assert SAMPLE_LABEL in served
    assert BUSY_TEXT in served
    assert MENU_HEADING in served


def test_page_head_request_has_no_body():
    response = _client().head("/")
    assert response.status_code == 200 and response.content == b""


@pytest.mark.parametrize("name", ["secret.py", "..%2Fpage_routes.py", "%2E%2E%2Fcall_slot.py", "index.htm", ""])
def test_only_the_page_files_are_served(name):
    assert _client().get(f"/page/{name}").status_code == 404


def test_api_restaurants_lists_both():
    response = _client().get("/api/restaurants")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    restaurants = {r["id"]: r for r in response.json()}
    assert set(restaurants) == {"bundu_khan", "crumble"}
    crumble = restaurants["crumble"]
    assert crumble["name"] == "Crumble" and crumble["sample"] is True
    assert crumble["cuisine"] == "Cookies, brownies and shakes"
    assert crumble["goal"] == {
        "what": "A box of 4 cookies and 2 shakes", "budget_pkr": "2500", "avoid": [], "deliver_by": "22:00",
    }
    assert crumble["menu"][0]["items"][0] == {"name": "chocolate chip cookie", "price_pkr": "280"}
    assert crumble["delivery_fee_pkr"] == "120" and crumble["delivery_minutes"] == 40
    assert restaurants["bundu_khan"]["name"] == "Bundu Khan"


def test_api_restaurants_has_no_extra_fields():
    for restaurant in _client().get("/api/restaurants").json():
        assert set(restaurant) == RESTAURANT_KEYS
        assert set(restaurant["goal"]) == {"what", "budget_pkr", "avoid", "deliver_by"}
        for section in restaurant["menu"]:
            assert set(section) == {"name", "items"}
            for item in section["items"]:
                assert set(item) == {"name", "price_pkr"}


def test_api_restaurants_broken_folder_is_a_plain_500(tmp_path):
    (tmp_path / "bad.yaml").write_text("name: [unclosed\n", encoding="utf-8")
    response = _client(tmp_path).get("/api/restaurants")
    assert response.status_code == 500
    assert response.json() == {"error": "restaurants_unavailable", "message": "The restaurants could not be loaded"}


def test_page_uses_text_content_only():
    script = _app_js()
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert sink not in script, sink
    assert "textContent" in script


def test_page_loads_no_external_fonts_or_trackers():
    html = (PAGE_DIR / "index.html").read_text(encoding="utf-8")
    css = (PAGE_DIR / "style.css").read_text(encoding="utf-8")
    assert "http://" not in html + css and "https://" not in html + css
    assert "@import" not in css and "@font-face" not in css
    # app.js reaches out only to the pinned Pipecat client modules
    hosts = set(re.findall(r"https?://([^/\"'`]+)", _app_js()))
    assert hosts == {"esm.sh"}


def test_page_pins_the_client_versions_the_server_bundles():
    script = _app_js()
    assert "https://esm.sh/@pipecat-ai/client-js@1.16.0" in script
    assert "https://esm.sh/@pipecat-ai/small-webrtc-transport@1.11.2?deps=@pipecat-ai/client-js@1.16.0" in script


def test_page_posts_start_itself_to_read_the_server_message():
    """The JS client's startBot drops our 409/400 message, so the page sends POST /start with fetch."""
    script = _app_js()
    assert 'fetch("/start"' in script
    assert "/sessions/" in script and "/api/offer" in script
    assert "startBotAndConnect" not in script


def test_dev_client_route_not_shadowed():
    app = FastAPI()
    before = {getattr(r, "path", None) for r in app.routes}
    register_page(app, restaurants_dir=RESTAURANTS)
    added = [getattr(r, "path", "") for r in app.routes if getattr(r, "path", None) not in before]
    assert sorted(added) == ["/", "/api/restaurants", "/page/{name}"]
    assert not any(path.startswith("/client") for path in added)

    client = _client()
    assert client.get("/client/").json() == {"dev": "client"}


def test_register_page_twice_adds_the_routes_once():
    app = FastAPI()
    register_page(app, restaurants_dir=RESTAURANTS)
    count = len(app.routes)
    register_page(app, restaurants_dir=RESTAURANTS)
    assert len(app.routes) == count


def test_bot_serve_registers_the_page_before_starting_the_runner():
    import bot

    app, seen = FastAPI(), []

    def main():
        seen.append(TestClient(app, follow_redirects=False).get("/").status_code)

    bot.serve(app=app, main=main)
    assert seen == [200]
