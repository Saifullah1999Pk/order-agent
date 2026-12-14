"""What Whisper heard: pure text checks on transcripts (no Whisper, no framework)."""

import re
from collections.abc import Iterable
from typing import Any

from loguru import logger

NO_SPEECH_PROB = 0.4  # local Whisper's default threshold


def _field(segment: Any, name: str) -> Any:
    return segment.get(name) if isinstance(segment, dict) else getattr(segment, name, None)


def speech_text(segments: Iterable[Any], threshold: float = NO_SPEECH_PROB) -> str:
    """The text of the segments that are probably speech, like local Whisper keeps them."""
    kept = [str(_field(s, "text") or "").strip() for s in segments if (_field(s, "no_speech_prob") or 0.0) < threshold]
    return " ".join(t for t in kept if t)


# Whisper itself calls a segment silence only above 0.6 no-speech probability and below -1.0 average log probability.
# Measured on Saif's 25 recordings of 2026-12-06, clean and with added noise (faster-whisper small): his words reach
# 0.58 ("For 150 rupees." 0.42), scoring -0.2 to -1.2; noise, hum, clicks and silence give 0.61-0.89 and -0.79 to -0.99.
WHISPER_SILENCE_PROB = 0.6
MAX_NO_SPEECH_PROB = 0.8  # above this a segment is dropped whatever its words score


def _confident(segment: Any, threshold: float) -> bool:
    no_speech, logprob = _field(segment, "no_speech_prob") or 0.0, _field(segment, "avg_logprob")
    if no_speech < threshold:
        return True
    if logprob is None or no_speech > MAX_NO_SPEECH_PROB:
        return False
    return logprob > (-1.0 if no_speech <= WHISPER_SILENCE_PROB else -0.7)


def confident_speech(segments: Iterable[Any], threshold: float = NO_SPEECH_PROB) -> str:
    """speech_text, but a segment over the threshold is kept when its words score well, and every dropped one is
    logged (live call 20261214-073703: 5.8 s of the caller's speech vanished without a trace)."""
    kept = []
    for segment in segments:
        text = str(_field(segment, "text") or "").strip()
        if _confident(segment, threshold):
            kept.append(text)
            continue
        logprob = _field(segment, "avg_logprob")
        secs = (_field(segment, "end") or 0.0) - (_field(segment, "start") or 0.0)
        logger.warning(f"Dropped a segment as probably not speech: {text!r} (no_speech_prob "
                       f"{_field(segment, 'no_speech_prob') or 0.0:.2f}, avg_logprob "
                       f"{'n/a' if logprob is None else f'{logprob:.2f}'}, {secs:.1f} s)")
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


# Whisper often writes a spoken rupee price as dollars and cents: "six fifty" -> "$6.50", "eighteen forty" -> "18.40"
# (Saif's live calls 20261214-073542 and 073703). Rupee prices here have no paisa, so one or two digits, a point and
# exactly two digits are one joined number. Amounts in another unit, times and dotted numbers are left alone.
_DOLLAR = re.compile(r"\$\s?(?=\d)")
_JOINED_AMOUNT = re.compile(r"(?<![\d:/])(?<!\d[.,])(?<![A-Za-z]-)([1-9]\d?)\.(\d\d)(?![.,:/]?\d|\w|-(?!\d{1,2}\.\d\d\b)\d)")
_OTHER_UNIT_AFTER = re.compile(
    r"\s*(?:%|(?:per\s?cent|percent|lit(?:re|er)s?|ltrs?|l|ml|kgs?|kilos?|g|grams?|inch(?:es)?|km|hours?|hrs?|minutes?"
    r"|mins?|stars?|k|hundred|thousand|lakhs?|lacs?|million)\b)", re.I)
_CLOCK_AFTER = re.compile(
    r"\s*(?:[ap]\.?\s?m\b|o['\u2019]?\s?clock\b|tonight\b|(?:in\s+the\s+)?(?:morning|afternoon|evening)\b|at\s+night\b)", re.I)
_CLOCK_BEFORE = re.compile(  # "by 8.15", "we close at 10.30"; not "malai boti is at 7.90"
    r"\b(?:by|until|till|before|after|since)\s+$"
    r"|\b(?:open|opens|close|closes|closed|arrives?|reach|reaches|ready|delivered?|come|comes|there|here)\b"
    r"[^.?!,;\d]{0,20}\b(?:at|around|about)\s+$", re.I)


def as_rupees(text: str) -> str:
    """A transcript with its rupee amounts as they were said: "$6.50" -> "650", "$2,490" -> "2,490"."""

    def join(match: re.Match) -> str:
        before, after = text[:match.start()], text[match.end():]
        if _OTHER_UNIT_AFTER.match(after):
            return match.group(0)
        is_clock = int(match.group(1)) <= 23 and int(match.group(2)) < 60
        if is_clock and (_CLOCK_AFTER.match(after) or _CLOCK_BEFORE.search(before)):
            return match.group(0)
        return match.group(1) + match.group(2)

    text = _DOLLAR.sub("", text)
    return _JOINED_AMOUNT.sub(join, text)
