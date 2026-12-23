"""CI's voice job (spec 014): replay the approved voiceregress tests in voice-tests/ (order_agent/evaltools/voice_ci.py).

    uv run --with "voiceregress @ git+https://github.com/Saifullah1999Pk/voiceregress@f2d63c2c3875d03952fdb87833d0d579b3fa3e90" python voice_ci.py

(v0.1.0, pinned by its commit: .github/workflows/ci.yml)
"""

from __future__ import annotations

import sys

from order_agent.evaltools.voice_ci import main

if __name__ == "__main__":
    sys.exit(main())
