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
