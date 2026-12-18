"""The local Whisper prompt for a restaurant call (moved from heads/voice/fast_stt.py, spec 011)."""

import re

from order_agent.model.brief import OrderBrief

# Dishes a Pakistani restaurant may name on a call whether or not they are in the brief or menu: Deepgram's key terms
# besides the hint (Saif's Linphone call 2026-12-18 heard "chicken pickup" for tikka and "chicken thigh" for karahi).
# Not added to local Whisper's prompt, which works best with the call's own names only.
COMMON_DISHES: tuple[str, ...] = (
    "karahi", "chicken karahi", "mutton karahi", "tikka", "chicken tikka", "boti", "seekh kabab", "chapli kabab",
    "biryani", "pulao", "raita", "naan", "roti", "paratha", "daal", "haleem", "nihari", "korma", "qorma", "handi",
    "jalfrezi", "sajji", "tandoori", "pakora", "samosa", "lassi", "kheer", "gulab jamun", "zarda",
)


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
