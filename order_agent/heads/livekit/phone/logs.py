"""LiveKit's own log lines name the participant that a caller's phone is: ``sip_`` and the number, or a hash of it that is
the same on every call. Caller ID is personal data, so our processes take it out before a line is written (spec 012)."""

from __future__ import annotations

import logging
import re
from typing import Any

LOGGERS = ("livekit", "livekit.agents", "livekit.plugins.google", "livekit.plugins.silero")  # a filter sees only its own
_CALLER = re.compile(r"\bsips?:[^@\s\"'>]+@|\bsip_\+?\w+|\bPhone \+?\d+|(?<![\w.-])\+\d{7,15}\b")
HIDDEN = "the caller"
_PLAIN = logging.Formatter()


def _hidden(value: Any) -> Any:
    if isinstance(value, str):
        return _CALLER.sub(HIDDEN, value)
    if isinstance(value, dict):
        return {key: _hidden(one) for key, one in value.items()}
    if isinstance(value, (list, tuple)) and type(value) in (list, tuple):
        return type(value)(_hidden(one) for one in value)
    return value


class _HideCallers(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        for name, value in list(record.__dict__.items()):
            if name not in ("name", "pathname", "filename", "module", "funcName"):
                record.__dict__[name] = _hidden(value)
        if record.exc_info:  # handlers write it out after us, so it becomes text here if it names anybody
            whole = _PLAIN.formatException(record.exc_info)
            if (text := _hidden(whole)) != whole:
                record.exc_info, record.exc_text = None, text
        return True


def hide_callers() -> None:
    """For this process; asking again changes nothing."""
    for name in LOGGERS:
        logger = logging.getLogger(name)
        if not any(isinstance(one, _HideCallers) for one in logger.filters):
            logger.addFilter(_HideCallers())
