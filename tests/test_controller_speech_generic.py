"""The generic speech filter (spec 011, T013): the once-lines come from the job, not from restaurant constants."""
from pathlib import Path

import order_agent.controller.speech as speech
from architecture import imported_modules
from order_agent.controller.job import OnceLine
from order_agent.controller.speech import SpokenTextGuard

LINE = "I won't order today. Thank you, goodbye."


def test_controller_speech_has_no_goodbye_constants():
    for name in ("_OVER_BUDGET", "_MISMATCH", "_ORDER", "_NO_PRICES", "_GOODBYE_SENTENCES", "OVER_BUDGET_GOODBYE",
                 "MISMATCH_GOODBYE", "ORDER_GOODBYE", "NO_PRICES_GOODBYE"):
        assert not hasattr(speech, name), name
    names = imported_modules(Path(speech.__file__).read_text(encoding="utf-8"), "order_agent.controller")
    assert not any(n == "order_agent.model.rules" or n.startswith("order_agent.model.rules.") for n in names)
    assert not any(n.startswith("order_agent.jobs") for n in names)


async def _say(guard, *sentences):
    return [await guard(s, "sentence") for s in sentences]


async def test_once_lines_reported_once():
    calls = []
    guard = SpokenTextGuard((OnceLine(LINE, lambda: calls.append("said")),))
    assert await _say(guard, "I won't order today.") == ["I won't order today."]
    assert calls == []  # not said in full yet
    assert await _say(guard, "Thank you, goodbye.") == ["Thank you, goodbye."]
    assert calls == ["said"]
    assert await _say(guard, "I won't order today.", "Thank you, goodbye.") == ["", ""]  # repeats are dropped
    assert calls == ["said"]
    assert await _say(guard, "Something else.", "Something else.") == ["Something else.", "Something else."]


async def test_ignored_once_line_may_be_said_again():
    verdicts, calls = [False, True], []

    def on_said():
        calls.append("said")
        return verdicts.pop(0)

    guard = SpokenTextGuard((OnceLine(LINE, on_said),))
    assert await _say(guard, *LINE.replace("today. ", "today.|").split("|")) == ["I won't order today.", "Thank you, goodbye."]
    assert calls == ["said"]  # ignored: may be said again
    assert await _say(guard, "I won't order today.", "Thank you, goodbye.") == ["I won't order today.", "Thank you, goodbye."]
    assert calls == ["said", "said"]  # accepted this time
    assert await _say(guard, "Thank you, goodbye.") == [""]
    none_line = SpokenTextGuard((OnceLine("Bye now.", lambda: None),))  # None is not "ignored"
    assert await _say(none_line, "Bye now.", "Bye now.") == ["Bye now.", ""]


async def test_job_spoken_text_empty_drops_sentence():
    spoken = []
    guard = SpokenTextGuard((), spoken_text=lambda s: "" if "999" in s else s, on_spoken=spoken.append)
    assert await _say(guard, "That is Rs 999.", "Thank you.") == ["", "Thank you."]
    assert spoken == ["Thank you."]


async def test_filter_order_is_code_phone_job_rewrite_oncelines():
    """Generic filter (code-like text, then phone numbers), then the job's hook, then the acknowledgement rewrite,
    then the once-lines: today's order, in which a once-line is matched after the rewrite (so "Okay, thank you,
    goodbye." right after a spoken "Okay." still counts as the goodbye line)."""
    seen, calls = [], []

    def job_hook(sentence):
        seen.append(("job", sentence))
        return sentence

    def rewrite(sentence):
        seen.append(("rewrite", sentence))
        return sentence.replace("Okay, thank", "Thank")

    guard = SpokenTextGuard((OnceLine("Thank you, goodbye.", lambda: calls.append("said")),),
                            spoken_text=job_hook, on_spoken=lambda s: seen.append(("spoken", s)), rewrite=rewrite)
    assert await guard("Call set_fees now.", "sentence") == ""  # code-like: dropped before the job sees it
    assert ("job", "Call set_fees now.") not in seen
    seen.clear()
    assert await guard("My number is 0300-0000000.", "sentence") == "My number is 0 3 0 0, 0 0 0 0 0 0 0."
    assert seen == [("job", "My number is 0 3 0 0, 0 0 0 0 0 0 0."), ("rewrite", "My number is 0 3 0 0, 0 0 0 0 0 0 0."),
                    ("spoken", "My number is 0 3 0 0, 0 0 0 0 0 0 0.")]
    assert await guard("Okay, thank you, goodbye.", "sentence") == "Thank you, goodbye."
    assert calls == ["said"]
