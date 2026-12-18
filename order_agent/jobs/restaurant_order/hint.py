"""The local Whisper prompt for a restaurant call (moved from heads/voice/fast_stt.py, spec 011)."""

import re

from order_agent.model.brief import OrderBrief


def stt_hint(brief: OrderBrief, menu_names: list[str] | None = None) -> str:
    """The local Whisper prompt: only item names (Saif's recordings, 2026-12-06: "cry" and "pull out" for karahi and
    pulao without it, right with it; no fee or "Rs" words, which the Groq hint had and got echoed back). The names are
    the restaurant menu's when given (menu mode has no wanted lines before a plan), else the brief's items and
    substitutes. Parenthesised sizes like "(half)" are dropped to keep plain words."""
    if menu_names is not None:
        names = [re.sub(r"\s+", " ", re.sub(r"\([^)]*\)", " ", n)).strip() for n in menu_names]
    else:
        names = [n for line in brief.wanted for n in (line.item, *line.substitutes)]
    unique = list(dict.fromkeys(n for n in names if n))
    return f"Restaurant order: {', '.join(unique)}." if unique else "Restaurant order."
