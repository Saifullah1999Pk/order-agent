"""Whether what a caller says over the agent's goodbye is only a goodbye of their own ("Ok thanks, bye"), or real
words the agent has to answer ("Sorry, this is 650 rupees", live call 20261214-073542)."""

import re

_POLITE = frozenset("""
    bye goodbye good by see you later talk to soon take care have a nice great lovely day evening night one
    ok okay alright all right sure fine yes yeah yep ji haan acha achha theek hai great perfect cool
    thanks thank so very much for calling your call welcome you're youre
    sorry about that sir madam maam ma'am bhai dear allah khuda hafiz shukriya the and then well oh
""".split())
_PHRASES = re.compile(r"\b(?:no\s+(?:problem|worries|issue)|not\s+at\s+all)\b")

_NOT_ENOUGH = frozenset("sorry oh sir madam maam ma'am bhai and the then well so".split())  # "Sorry," opens a correction


def is_farewell(text: str) -> bool:
    """Only polite closing words, no question. Nothing at all is no farewell."""
    plain = _PHRASES.sub("okay", text.lower().replace(chr(0x2019), "'"))  # a curly apostrophe
    words = re.findall(r"[a-z0-9']+", plain)
    return "?" not in text and all(w in _POLITE for w in words) and not set(words) <= _NOT_ENOUGH
