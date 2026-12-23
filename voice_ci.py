"""CI's voice job (spec 014): replay the approved voiceregress tests in voice-tests/ (order_agent/evaltools/voice_ci.py).

    uv run --with "voiceregress @ git+https://github.com/Saifullah1999Pk/voiceregress@v0.1.0" python voice_ci.py
"""

from __future__ import annotations

import sys

from order_agent.evaltools.voice_ci import main

if __name__ == "__main__":
    sys.exit(main())
