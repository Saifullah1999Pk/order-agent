"""The call page at / (Task 8): the page, its static files and GET /api/restaurants on the runner's app."""

import re
from datetime import datetime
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


def _noon() -> datetime:
    return datetime(2026, 12, 9, 12, 0)  # a fixed Karachi clock: the files' 22:00 default is the pre-fill


def _runner_like_app(restaurants_dir: Path = RESTAURANTS, clock=_noon) -> FastAPI:
    """Our parts registered first (bot.serve), then what the runner's main() adds: /client and a / redirect."""
    app = FastAPI()
    register_page(app, restaurants_dir=restaurants_dir, clock=clock)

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


@pytest.mark.parametrize(
    "name",
    ["secret.py", "..%2Fpage_routes.py", "%2E%2E%2Fcall_slot.py", "index.htm", "", "vendor/", "vendor/x.mjs",
     "vendor/..%2Fapp.js", "vendor/%2E%2E/%2E%2E/page_routes.py", "../page_routes.py"],
)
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


def test_api_restaurants_prefills_a_deliver_by_the_restaurant_can_meet():
    """Final review #3: late in the evening the pre-fill is now + delivery minutes + 15, rounded up to 15."""
    app = _runner_like_app(clock=lambda: datetime(2026, 12, 9, 21, 30))
    restaurants = {r["id"]: r for r in TestClient(app).get("/api/restaurants").json()}
    assert restaurants["bundu_khan"]["goal"]["deliver_by"] == "22:30"
    assert restaurants["crumble"]["goal"]["deliver_by"] == "22:30"  # 21:30 + 40 + 15 = 22:25


def test_page_shows_the_server_400_text():
    script = _app_js()
    assert "data.message" in script and "response.status" in script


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
    assert not re.findall(r"https?://", _app_js())  # the Pipecat client is served from /page/vendor/, no CDN


def _imports(source: str) -> set[str]:
    """Every module specifier a script imports (static and dynamic)."""
    return set(re.findall(r"""(?<![\w$."'])(?:from\s*|import\s*\(?\s*)["']([^"']+)["']""", source))


def test_app_imports_only_the_vendored_client():
    script = _app_js()
    assert _imports(script) == {
        "/page/vendor/client-js.mjs?v=1.16.0", "/page/vendor/small-webrtc-transport.mjs?v=1.11.2"}


def test_vendored_client_files_are_served():
    client = _client()
    for name in ("client-js.mjs", "small-webrtc-transport.mjs"):
        response = client.get(f"/page/vendor/{name}")
        assert response.status_code == 200, name
        assert response.headers["content-type"].startswith("text/javascript"), name
        assert response.content == (PAGE_DIR / "vendor" / name).read_bytes()
    notices = client.get("/page/vendor/LICENSES.txt")
    assert notices.status_code == 200 and notices.headers["content-type"].startswith("text/plain")
    # the pinned versions (those the server's bundled developer client uses) and their BSD-2-Clause texts
    assert "@pipecat-ai/client-js@1.16.0" in notices.text
    assert "@pipecat-ai/small-webrtc-transport@1.11.2" in notices.text
    assert notices.text.count("Redistribution and use in source and binary forms") >= 2


def test_versioned_vendor_url_is_served_immutable():
    response = _client().get("/page/vendor/client-js.mjs?v=1.16.0")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_vendored_transport_shares_the_vendored_client_module():
    transport = (PAGE_DIR / "vendor" / "small-webrtc-transport.mjs").read_text(encoding="utf-8")
    client = (PAGE_DIR / "vendor" / "client-js.mjs").read_text(encoding="utf-8")
    assert _imports(transport) == {"./client-js.mjs?v=1.16.0"}  # one module: no second copy, no CDN
    assert _imports(client) == set()  # a single file with its dependencies bundled


def _contrast_with_white(hex_colour: str) -> float:
    def channel(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(int(hex_colour[i:i + 2], 16) / 255) for i in (1, 3, 5))
    luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return 1.05 / (luminance + 0.05)


def test_call_and_hang_up_buttons_keep_white_text_readable_in_light_and_dark():
    css = (PAGE_DIR / "style.css").read_text(encoding="utf-8")
    blocks = re.findall(r":root\s*\{(.*?)\}", css, re.DOTALL)
    assert len(blocks) == 2  # light, and the prefers-color-scheme: dark override
    for block in blocks:
        for name in ("--call", "--call-hover", "--hangup", "--hangup-hover"):
            colour = re.search(rf"{name}:\s*(#[0-9a-fA-F]{{6}});", block).group(1)
            assert _contrast_with_white(colour) >= 4.5, (name, colour)


def test_result_region_is_always_in_the_tree_with_a_valid_name():
    """A live region announces reliably only if it exists before its content changes."""
    html = (PAGE_DIR / "index.html").read_text(encoding="utf-8")
    region = re.search(r"<section id=\"result\"[^>]*>", html).group(0)
    assert "hidden" not in region and 'aria-live="polite"' in region
    assert "aria-labelledby" not in region and 'aria-label="Call result"' in region
    assert "result.hidden" not in _app_js()


def test_page_recovers_from_the_back_forward_cache():
    script = _app_js()
    assert 'addEventListener("pageshow"' in script and "persisted" in script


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
    assert sorted(added) == ["/", "/api/restaurants", "/page/{name:path}"]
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


def test_vendored_files_cache_long_page_files_do_not():
    """Final review (minor): the pinned vendor files never change; the page's own files must reload."""
    client = _client()
    for name in ("vendor/client-js.mjs", "vendor/small-webrtc-transport.mjs", "vendor/LICENSES.txt"):
        assert client.get(f"/page/{name}").headers["cache-control"] == "public, max-age=31536000, immutable", name
    for path in ("/", "/page/index.html", "/page/app.js", "/page/style.css"):
        assert client.get(path).headers["cache-control"] == "no-cache", path


def test_remote_audio_track_without_participant_is_played():
    """Saif's call (2026-12-10): the SmallWebRTC transport reports the bot's audio track with no participant,
    so a handler that requires one never plays the agent. Only a local (mic) track is skipped."""
    js = _app_js()
    start = js.index("RTVIEvent.TrackStarted")
    handler = js[start:js.index("});", start)]
    assert "!participant ||" not in handler
    assert "participant?.local" in handler
