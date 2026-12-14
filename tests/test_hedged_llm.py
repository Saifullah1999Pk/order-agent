"""The first of two LLMs to answer is used (Saif's calls 20261214-162227 and 163124 ended on slow Gemini replies)."""

import time

import pytest
from livekit.agents import APIConnectionError, APIConnectOptions, llm

from livekit_fakes import ScriptedLLM
from order_agent.heads.livekit.hedged_llm import HedgedLLM


def _say(text: str):
    return llm.ChatChunk(id="x", delta=llm.ChoiceDelta(role="assistant", content=text))


async def _ask(models, *, hedge=0.1, limit=0.6) -> tuple[str, float]:
    ctx = llm.ChatContext()
    ctx.add_message(role="user", content="Yes.")
    started, text = time.perf_counter(), ""
    hedged = HedgedLLM(models, hedge_secs=hedge, limit_secs=limit)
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


async def test_it_fails_only_when_every_model_has_failed():
    with pytest.raises(APIConnectionError, match="every model failed"):
        await _ask([ScriptedLLM([(5, [_say("a")])]), ScriptedLLM([(5, [_say("b")])])], hedge=0.1, limit=0.3)
