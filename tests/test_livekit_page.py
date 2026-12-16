"""The LiveKit call page's static files (spec 011, contracts/page-agent-messages.md, research R8)."""
import re
from pathlib import Path

PAGE = Path(__file__).resolve().parent.parent / "order_agent" / "heads" / "livekit" / "page"
VENDOR = PAGE / "vendor"

# An import that would make the browser fetch code from another site: from "https://...", import("//...").
_REMOTE_IMPORT = re.compile(r"""(?:\bfrom|\bimport)\s*\(?\s*["'](?:https?:)?//""")


def test_vendor_module_present_and_licensed():
    module = VENDOR / "livekit-client.esm.mjs"
    assert module.is_file()
    source = module.read_text(encoding="utf-8")
    assert "export{" in source.replace(" ", "")  # an ES module the page can import
    assert _REMOTE_IMPORT.search(source) is None
    assert _REMOTE_IMPORT.search('import { Room } from "https://cdn.example/livekit.mjs";')  # the check works
    licenses = (VENDOR / "LICENSES.txt").read_text(encoding="utf-8")
    assert "livekit-client 2.26.3" in licenses
    assert "Apache-2.0" in licenses


INDEX = PAGE / "index.html"
APP = PAGE / "app.js"
STYLE = PAGE / "style.css"
VENDOR_PATH = "/livekit/vendor/livekit-client.esm.mjs"


def _app() -> str:
    return APP.read_text(encoding="utf-8")


def _code(source: str) -> str:
    """The script without // comments (so a comment naming a banned API does not count)."""
    return "\n".join(line.split("//")[0] if not line.lstrip().startswith("//") else "" for line in source.splitlines())


def test_page_loads_its_own_files_and_the_vendored_client_only():
    index = INDEX.read_text(encoding="utf-8")
    assert 'src="/livekit/app.js"' in index and 'href="/livekit/style.css"' in index
    for source in (index, _app(), STYLE.read_text(encoding="utf-8")):
        assert "http://" not in source and "https://" not in source and "//cdn" not in source
        assert _REMOTE_IMPORT.search(source) is None
    imports = re.findall(r"""import\s*\(\s*["']([^"']+)["']""", _app()) + re.findall(
        r"""\bfrom\s*["']([^"']+)["']""", _app())
    assert imports and all(path.split("?")[0] == VENDOR_PATH for path in imports)


def test_page_writes_text_with_textcontent_only():
    code = _code(_app())
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert banned not in code, banned
    assert "textContent" in code
    assert "innerHTML" not in INDEX.read_text(encoding="utf-8")


def test_page_registers_transcription_and_call_result_handlers():
    code = _code(_app())
    assert re.search(r"""registerTextStreamHandler\(\s*["']lk\.transcription["']""", code)
    assert re.search(r"""registerTextStreamHandler\(\s*["']order-agent\.call_result["']""", code)
    for name in ("lk.segment_id", "lk.transcription_final", "lk.agent.state"):
        assert name in code, name
    assert "ParticipantAttributesChanged" in code
    assert "TrackSubscribed" in code and ".attach(" in code  # the agent's audio track on the <audio> element


def test_page_timeouts_30s_connect_20s_agent_join():
    code = _code(_app())
    assert re.search(r"CONNECT_TIMEOUT_MS\s*=\s*30000\b", code)
    assert re.search(r"AGENT_JOIN_TIMEOUT_MS\s*=\s*20000\b", code)
    assert "The agent did not join the call. Try again in a minute." in code
    assert "The call ended early" in code


def test_page_renders_jobs_generically():
    code = _code(_app())
    index = INDEX.read_text(encoding="utf-8")
    assert "/api/livekit/jobs" in code and "/api/livekit/join" in code
    for job_specific in ("restaurant_order", "help_line", "bundu_khan", "budget_pkr", "deliver_by", "biryani"):
        assert job_specific not in code and job_specific not in index, job_specific
    for field_type in ('"text"', '"number"', '"list"', '"time"'):
        assert field_type in code, field_type
    for key in ("choices", "fields", "defaults", "sections", "facts", "subtitle", "summary", "lines", "amount_pkr"):
        assert key in code, key


def test_microphone_constraints():
    code = _code(_app())
    for constraint in ("echoCancellation: true", "noiseSuppression: true", "autoGainControl: true"):
        assert constraint in code, constraint
    assert "setMicrophoneEnabled(true" in code


def test_busy_and_error_messages_come_from_server():
    code = _code(_app())
    assert "data.message" in code
    for server_text in ("Someone is on a call right now", "The call service is unavailable", "Request too large"):
        assert server_text not in code, server_text  # shown from the server's answer, never duplicated here


# --- phone calls (spec 012 US1, FR-002, FR-015)


def _function(name: str) -> str:
    """The source of one top-level function of the page's script."""
    code = _code(_app())
    start = re.search(rf"^(?:async )?function {name}\(", code, re.M)
    assert start, name
    return code[start.start():code.index("\n}", start.start())]


def test_the_phone_panel_is_hidden_until_the_server_offers_phones():
    index = INDEX.read_text(encoding="utf-8")
    assert re.search(r'<div id="phone-panel"[^>]* hidden>', index)
    assert "Call by phone" in index
    render = _function("renderPhones")
    assert "job.phones" in render and "ui.phonePanel.hidden" in render


def test_a_phone_call_sends_only_the_id_of_a_saved_phone():
    start = _function("startPhoneCall")
    assert "/api/livekit/phone-call" in start and "phone_id: phone.id" in start
    assert "sip:" not in _code(_app()) and "tel:" not in _code(_app())


def test_a_phone_call_never_asks_for_the_microphone_and_plays_no_audio():
    for name in ("startPhoneCall", "watchPhoneCall", "followPhoneCall"):
        source = _function(name)
        assert "checkMicrophone" not in source and "setMicrophoneEnabled" not in source, name
    assert "autoSubscribe: false" in _function("watchPhoneCall")
    assert "checkMicrophone" in _function("startCall")  # the browser call is as before


def test_a_reloaded_page_finds_its_phone_call_again():
    """Review M5: the call's id is kept for this tab only, and forgotten when the call is over."""
    code = _code(_app())
    assert "sessionStorage" in code and "localStorage" not in code
    assert "followPhoneCall" in _function("resumePhoneCall")
    assert "resumePhoneCall()" in _function("loadJobs")
    assert "rememberPhoneCall" in _function("startPhoneCall")


def test_the_page_shows_each_step_and_can_cancel():
    code = _code(_app())
    for step in ("dialling", "ringing", "answered", "waiting_retry", "ending", "finished"):
        assert step in code, step
    for result in ("busy", "no_answer", "declined", "voicemail", "fault", "cancelled"):
        assert re.search(rf"\b{result}:", code), result
    assert 'method: "DELETE"' in code
    assert "attempts" in _function("attemptText")
