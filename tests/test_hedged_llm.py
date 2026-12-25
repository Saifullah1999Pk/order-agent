"""The first of two LLMs to answer is used (Saif's calls 20261214-162227 and 163124 ended on slow Gemini replies)."""

import asyncio
import time

import pytest
from livekit.agents import APIConnectionError, APIConnectOptions, APIStatusError, llm

from livekit_fakes import ScriptedLLM
from order_agent.heads.livekit.hedged_llm import HedgedLLM


def _say(text: str):
    return llm.ChatChunk(id="x", delta=llm.ChoiceDelta(role="assistant", content=text))


async def _ask(models, *, hedge=0.1, limit=0.6, **options) -> tuple[str, float]:
    ctx = llm.ChatContext()
    ctx.add_message(role="user", content="Yes.")
    started, text = time.perf_counter(), ""
    hedged = HedgedLLM(models, hedge_secs=hedge, limit_secs=limit, retry_secs=0.05, **options)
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

    def __init__(self, failures: int, text: str = "Go ahead.", *, retryable: bool = True, status: int = 0) -> None:
        super().__init__()
        self.failures, self.text, self.retryable, self.status, self.asked = failures, text, retryable, status, 0
        self.times: list[float] = []

    def chat(self, **kwargs):
        self.asked += 1
        self.times.append(time.perf_counter())
        if self.asked <= self.failures:
            if self.status:
                raise APIStatusError("You exceeded your current quota", status_code=self.status, retryable=False)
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


async def test_a_model_that_keeps_refusing_is_asked_again_less_and_less_often():
    """Call 9c36b5a4 (2026-12-25): out of quota, both models were asked again every second for 20 s, and each refusal
    counted against the quota too. Each wait is twice the one before."""
    first, second = _Flaky(99, status=429), _Flaky(99, status=429)
    with pytest.raises(APIConnectionError, match="every model failed"):
        await _ask([first, second], limit=0.2, refused_secs=1.0)
    gaps = [later - earlier for earlier, later in zip(first.times, first.times[1:])]
    assert len(gaps) >= 4 and all(gap >= 0.9 * 0.05 * 2 ** n for n, gap in enumerate(gaps))  # 0.05, 0.1, 0.2, 0.4


async def test_refusals_ask_few_times_however_long_the_wait():
    first, second = _Flaky(99, status=429), _Flaky(99, status=429)
    with pytest.raises(APIConnectionError):
        await _ask([first, second], limit=0.2, refused_secs=1.5)
    assert first.asked <= 7 and second.asked <= 7  # every 0.05 s it was 30 each


async def test_models_out_of_quota_are_waited_for_past_the_reply_limit():
    """A quota of so many requests a minute comes back within the minute: the reply limit is for a slow model."""
    first, second = _Flaky(4, status=429), _Flaky(99, status=429)
    text, took = await _ask([first, second], limit=0.2, refused_secs=2.0)
    assert text == "Go ahead." and took > 0.2


async def test_the_caller_hears_a_wait_line_while_every_model_refuses():
    first, second = _Flaky(3, status=429), _Flaky(99, status=429)
    text, _ = await _ask([first, second], limit=0.2, refused_secs=2.0, wait_line="One moment, please. ")
    assert text == "One moment, please. Go ahead."


async def test_a_model_that_answers_needs_no_wait_line():
    first, second = _Flaky(1, status=429), ScriptedLLM([(0, [_say("Go ahead.")])])
    text, _ = await _ask([first, second], hedge=5, refused_secs=2.0, wait_line="One moment, please. ")
    assert text == "Go ahead."


async def test_the_wait_line_is_said_once():
    first, second = _Flaky(4, status=429), _Flaky(99, status=429)
    text, _ = await _ask([first, second], limit=0.2, refused_secs=2.0, wait_line="One moment, please. ")
    assert text.count("One moment") == 1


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


async def test_every_request_is_counted_so_a_call_can_be_measured():
    """Call 9c36b5a4 used up a minute's quota and the log could not say how many requests it had made."""
    first, second = _Flaky(1, status=429), ScriptedLLM([(0, [_say("Go ahead.")])])
    hedged = HedgedLLM([first, second], hedge_secs=5, limit_secs=0.6, retry_secs=0.05)
    for _ in range(2):
        ctx = llm.ChatContext()
        ctx.add_message(role="user", content="Yes.")
        async with hedged.chat(chat_ctx=ctx) as stream:
            async for _chunk in stream:
                pass
    assert hedged.requests == first.asked + len(second.requests) == 3


async def _one(hedged):
    ctx = llm.ChatContext()
    ctx.add_message(role="user", content="Yes.")
    text = ""
    # no LiveKit retries, as in a call (session_factory.LLM_CONN_OPTIONS): the hedged LLM's own are under test
    async with hedged.chat(chat_ctx=ctx, conn_options=APIConnectOptions(max_retry=0, timeout=5)) as stream:
        async for chunk in stream:
            text += (chunk.delta.content or "") if chunk.delta else ""
    return text


async def test_a_model_out_of_quota_is_asked_last_for_a_while():
    """2026-12-26: two of the three models were out of their daily quota, and every request asked both of them first:
    two refusals and about a second lost before each reply."""
    first, second = _Flaky(99, status=429), ScriptedLLM([(0, [_say("One.")]), (0, [_say("Two.")])])
    hedged = HedgedLLM([first, second], hedge_secs=5, limit_secs=0.6, retry_secs=5, rest_secs=0.3)
    assert await _one(hedged) == "One." and first.asked == 1
    assert await _one(hedged) == "Two." and first.asked == 1  # resting: the other one is asked first
    await asyncio.sleep(0.35)
    second.scripts.append((0, [_say("Three.")]))
    assert await _one(hedged) == "Three." and first.asked == 2  # rested: asked first again


async def test_a_resting_model_is_still_asked_when_the_others_fail():
    first, second = _Flaky(1, status=429), _Flaky(99, status=429)
    hedged = HedgedLLM([first, second], hedge_secs=5, limit_secs=0.6, retry_secs=10, rest_secs=10)
    with pytest.raises(APIConnectionError):
        await _one(hedged)  # both refuse: both rest
    assert await _one(hedged) == "Go ahead."  # first answers its second request
