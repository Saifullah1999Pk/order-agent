"""What Whisper heard: pure text checks on transcripts (no Whisper, no framework)."""

import re
from collections.abc import Iterable
from typing import Any

NO_SPEECH_PROB = 0.4  # local Whisper's default threshold


def _field(segment: Any, name: str) -> Any:
    return segment.get(name) if isinstance(segment, dict) else getattr(segment, name, None)


def speech_text(segments: Iterable[Any], threshold: float = NO_SPEECH_PROB) -> str:
    """The text of the segments that are probably speech, like local Whisper keeps them."""
    kept = [str(_field(s, "text") or "").strip() for s in segments if (_field(s, "no_speech_prob") or 0.0) < threshold]
    return " ".join(t for t in kept if t)


_HINT_PREFIX = re.compile(r"\brestaurant\s+order\b")




def echoes_hint(text: str, hint: str, menu: bool = False) -> bool:
    """Whether a transcript is only the hint coming back (four or more words, nearly all of them hint words). With a
    menu hint, a restaurant naming a few of its dishes is all hint words too (final review: "Chicken tikka, malai
    boti, mutton seekh kabab." was dropped), so it is an echo only when it also has the hint's "restaurant order"
    prefix or reproduces at least 70% of the hint's distinct words."""
    hint_words = set(re.findall(r"[a-z]+", hint.lower()))
    words = re.findall(r"[a-z]+", text.lower())
    if not (len(words) >= 4 and sum(w in hint_words for w in words) >= 0.9 * len(words)):
        return False
    if not menu:
        return True
    return bool(_HINT_PREFIX.search(" ".join(words))) or len(hint_words & set(words)) >= 0.7 * len(hint_words)


# What Whisper writes for silence or noise, learned from video captions (Saif's live call 20261210-141442: "Thank you
# for watching, please subscribe to my channel ..." after the restaurant's last line). A transcript is dropped only
# when it is made of these and filler words, so a real "Thank you, your order is confirmed." is kept.
_PHANTOMS = re.compile(r"\b(?:" + "|".join((
    r"thank(?:s| you)(?: so much| very much)? for watching",
    r"(?:please )?(?:like and )?subscribe(?: to (?:my|our|the) channel)?",
    r"(?:if you )?(?:like|liked|enjoyed) (?:this|the) video",
    r"(?:don'?t forget to )?(?:press|hit|click|ring|smash) the (?:bell|notification bell)(?: icon| button)?",
    r"(?:to )?get notifications?(?: (?:of|for|about))?(?: all)?(?: (?:my|our))?(?: (?:latest|new))?(?: (?:updates|videos))?",
    r"see you (?:in the |guys in the )?next (?:video|time|one)",
)) + r")\b")
_PHANTOM_FILLERS = {"and", "also", "so", "please", "oh", "okay", "ok", "guys", "everyone", "bye", "thank", "thanks", "you",
                    "don't", "dont", "forget", "to"}


def is_whisper_phantom(text: str) -> bool:
    """Whether a transcript is only Whisper's silence phantoms ("Thank you for watching", "please subscribe", ...)
    with filler words, and not something the restaurant said."""
    words = re.sub(r"[^a-z' ]+", " ", text.lower().replace("\u2019", "'"))
    rest, found = _PHANTOMS.subn(" ", " ".join(words.split()))
    return found > 0 and all(w in _PHANTOM_FILLERS for w in rest.split())
