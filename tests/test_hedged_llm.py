"""The first of two LLMs to answer is used (Saif's calls 20261214-162227 and 163124 ended on slow Gemini replies)."""

import time

import pytest
from livekit.agents import APIConnectionError, APIConnectOptions, APIStatusError, llm

from livekit_fakes import ScriptedLLM
from order_agent.heads.livekit.hedged_llm import HedgedLLM


def _say(text: str):
    return llm.ChatChunk(id="x", delta=llm.ChoiceDelta(role="assistant", content=text))


async def _ask(models, *, hedge=0.1, limit=0.6) -> tuple[str, float]:
    ctx = llm.ChatContext()
    ctx.add_message(role="user", content="Yes.")
    started, text = time.perf_counter(), ""
    hedged = HedgedLLM(models, hedge_secs=hedge, limit_secs=limit, retry_secs=0.05)
    async with hedged.chat(chat_ctx=ctx, conn_options=APIConnectOptions(max_retry=0, timeout=limit)) as stream:
        async for chunk in stream:
            text += (chunk.delta.content or "") if chunk.delta else ""
    return text, time.perf_counter() - started


async def test_a_quick_first_model_is_the_only_one_asked():
    first, second = ScriptedLLM([(0, [_say("Yes, "), _say("go ahead.")])]), ScriptedLLM([(0, [_say("No")])])
    text, _ = await _ask([first, second])
    assert text == "Yes, go ahead." and not second.requests


async def test_the_second_model_answers_when_the_first_is_slow():
    first, second = ScriptedLLM([(0.5, [_say("late")])]), ScriptedLLM([(0, [_say("Go ahead.")])])
    text, took = await _ask([first, second])
    assert text == "Go ahead." and 0.1 <= took < 0.4


async def test_a_slow_first_model_is_not_thrown_away():
    """Call 163124: an answer due a moment after the limit was dropped, and then the other model was slow too."""
    first, second = ScriptedLLM([(0.25, [_say("Go ahead.")])]), ScriptedLLM([(0.5, [_say("later")])])
    text, took = await _ask([first, second])
    assert text == "Go ahead." and took < 0.45


async def test_a_gap_inside_the_reply_does_not_mix_the_two_models():
    first = ScriptedLLM([(0, [_say("Yes, "), 0.3, _say("go ahead.")])])
    second = ScriptedLLM([(0, [_say("No")])])
    text, _ = await _ask([first, second])
    assert text == "Yes, go ahead." and not second.requests


async def test_a_failed_model_is_replaced_at_once():
    class Broken(ScriptedLLM):
        def chat(self, **_kwargs):
            raise APIConnectionError("429")

    text, took = await _ask([Broken(), ScriptedLLM([(0, [_say("Go ahead.")])])], hedge=5)
    assert text == "Go ahead." and took < 1


class _Flaky(ScriptedLLM):
    """Refuses the first ``failures`` requests, then answers."""

    def __init__(self, failures: int, text: str = "Go ahead.", *, retryable: bool = True) -> None:
        super().__init__()
        self.failures, self.text, self.retryable, self.asked = failures, text, retryable, 0

    def chat(self, **kwargs):
        self.asked += 1
        if self.asked <= self.failures:
            raise APIConnectionError("high demand", retryable=self.retryable)
        self.scripts.append((0, [_say(self.text)]))
        return super().chat(**kwargs)


async def test_models_that_refuse_are_asked_again_for_as_long_as_there_is_time():
    """2026-12-14 18:02 on the server: both models said "high demand" within 2 s and the call was ended."""
    first, second = _Flaky(3), _Flaky(99)
    text, _ = await _ask([first, second], hedge=0.1, limit=2)
    assert text == "Go ahead." and first.asked == 4


async def test_a_request_the_model_can_never_take_is_not_repeated():
    first, second = _Flaky(99, retryable=False), _Flaky(99, retryable=False)
    with pytest.raises(APIConnectionError, match="every model failed"):
        await _ask([first, second], limit=2)
    assert first.asked == second.asked == 1


async def test_it_fails_once_every_model_has_failed_and_time_is_up():
    started = time.perf_counter()
    with pytest.raises(APIConnectionError, match="every model failed"):
        await _ask([ScriptedLLM([(5, [_say("a")])]), ScriptedLLM([(5, [_say("b")])])], hedge=0.1, limit=0.3)
    with pytest.raises(APIConnectionError, match="every model failed"):
        await _ask([_Flaky(99), _Flaky(99)], hedge=0.1, limit=0.3)
    assert time.perf_counter() - started < 2


class _BreaksOff(ScriptedLLM):
    """Sends ``chunks``, then fails as Google's 503 "high demand" does in the middle of a reply (the plugin marks it
    not retryable once anything has been sent). Asked again, it answers."""

    def __init__(self, chunks, text: str = "Hello. I would like to order.", status: int = 503) -> None:
        super().__init__()
        self.first, self.text, self.status, self.asked = chunks, text, status, 0

    def chat(self, **kwargs):
        self.asked += 1
        if self.asked > 1:
            self.scripts.append((0, [_say(self.text)]))
            return super().chat(**kwargs)
        chunks, status = self.first, self.status

        class Broken:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return None

            async def __aiter__(self):
                for chunk in chunks:
                    yield chunk
                raise APIStatusError("high demand", status_code=status, retryable=False)

        return Broken()


async def test_a_reply_that_breaks_off_before_a_whole_sentence_is_asked_again():
    """Phone call 20261216-105406: Gemini broke off at the start of its reply and the call was ended."""
    first, second = _BreaksOff([_say("Hello, I wou")]), ScriptedLLM([(5, [_say("late")])])
    text, _ = await _ask([first, second], hedge=0.1, limit=2)
    assert text == "Hello. I would like to order." and first.asked == 2


async def test_the_other_model_takes_over_a_reply_that_breaks_off():
    first, second = _BreaksOff([_say("Hello, I wou")], status=400), ScriptedLLM([(0, [_say("Go ahead.")])])
    text, _ = await _ask([first, second], hedge=5, limit=2)
    assert text == "Go ahead." and first.asked == 1


async def test_a_reply_that_breaks_off_after_a_whole_sentence_keeps_what_was_said():
    first, second = _BreaksOff([_say("Hello there. "), _say("What do")]), ScriptedLLM([(0, [_say("No")])])
    text, _ = await _ask([first, second], hedge=5, limit=2)
    assert text.startswith("Hello there. ") and "No" not in text and not second.requests


async def test_a_tool_call_already_sent_is_not_repeated_when_the_reply_breaks_off():
    call = llm.ChatChunk(id="x", delta=llm.ChoiceDelta(role="assistant", tool_calls=[
        llm.FunctionToolCall(name="set_fees", arguments="{}", call_id="c1")]))
    first, second = _BreaksOff([call]), ScriptedLLM([(0, [_say("No")])])
    await _ask([first, second], hedge=5, limit=2)
    assert first.asked == 1 and not second.requests
