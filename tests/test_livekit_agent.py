"""JobAgent: the job's instructions and tools on LiveKit, and the spoken-text filter in its llm_node (spec 011 T037,
plan "Key design points", contracts/job-interface.md guarantee 5). Text-mode AgentSession, scripted fake LLM."""

import asyncio
from types import SimpleNamespace

import pytest
from livekit.agents import AgentSession
from livekit.agents.llm import ChatContext
from livekit.agents.llm import ChatChunk, ChoiceDelta, FunctionToolCall
from livekit.agents.types import FlushSentinel

from livekit_fakes import NOW, FakeJob, RecordingHooks, ScriptedLLM, TextCapture, call, settle, text, written_reports
from order_agent.controller.session import CallSession
from order_agent.config import Settings
from order_agent.heads.livekit.agent import JobAgent, build_agent


def _call(tmp_path, job=None, hooks=None) -> CallSession:
    return CallSession(job or FakeJob(), reports_dir=tmp_path, now=NOW, hooks=hooks or RecordingHooks())


async def _start(call_session: CallSession, scripts, *, acknowledge: bool = True):
    fake = ScriptedLLM(scripts)
    agent = JobAgent(call_session, acknowledge=acknowledge)
    lk = AgentSession(llm=fake, max_tool_steps=10)
    await lk.start(agent)
    shown = TextCapture()
    lk.output.transcription = shown
    return lk, agent, fake, shown


def _assistant_texts(lk: AgentSession) -> list[str]:
    return [i.text_content for i in lk.history.items if i.type == "message" and i.role == "assistant"]


async def _source(chunks):
    for chunk in chunks:
        yield chunk


async def test_llm_node_filters_each_sentence(tmp_path, monkeypatch):
    written_reports(monkeypatch)
    s = _call(tmp_path)
    lk, _agent, _fake, shown = await _start(s, [(0, [
        text("Hello the"), text("re. See set_fees.py "), text("for that. Call me at 0300-1234567. Good"),
        text("bye now. Goodbye now."),
    ])])
    await lk.run(user_input="Hi.")
    assert [seg.strip() for seg in shown.segments()] == [  # one TTS segment per sentence
        "Hello there.", "Call me at 0 3 0 0, 1 2 3 4 5 6 7.", "Goodbye now."]
    assert _assistant_texts(lk) == ["Hello there. Call me at 0 3 0 0, 1 2 3 4 5 6 7. Goodbye now."]
    await lk.aclose()


async def test_dropped_sentence_not_spoken_not_in_transcript_not_in_context(tmp_path):
    job = FakeJob()
    s = _call(tmp_path, job)
    lk, _agent, fake, shown = await _start(s, [
        (0, [text("Sure. The tool said RuntimeError: over budget. Anything else?")]),
        (0, [text("Okay.")]),
    ])
    await lk.run(user_input="Hi.")
    await lk.run(user_input="No.")
    assert "RuntimeError" not in shown.text  # not spoken and not on the page
    assert _assistant_texts(lk)[0] == "Sure. Anything else?"  # the assistant message, i.e. the context
    assert all("RuntimeError" not in str(item) for item in fake.requests[1][0].items)
    assert "Sure." in job.speaking_lines and all("RuntimeError" not in t for t in job.speaking_lines)
    await lk.aclose()


async def test_tool_call_chunks_pass_through_unchanged(tmp_path):
    agent = JobAgent(_call(tmp_path))
    tool_chunk = call("set_price", {"price": 900})
    usage_only = ChatChunk(id="u", delta=None)
    out = [c async for c in agent.spoken_stream(_source([text("One moment."), tool_chunk, usage_only]))]
    assert len(out) == 4 and out[0] == "One moment." and isinstance(out[1], FlushSentinel)  # the sentence, then its end
    assert out[2] is tool_chunk and out[3] is usage_only  # after the words said before it (review of 2026-12-14, I1)


async def test_once_line_end_ends_call(tmp_path, monkeypatch):
    reports = written_reports(monkeypatch)
    hooks = RecordingHooks()
    s = _call(tmp_path, hooks=hooks)
    lk, _agent, _fake, _shown = await _start(s, [(0, [text("Thanks for your time. Goodbye now.")])])
    await lk.run(user_input="That's all.")
    await settle()
    assert [(r.outcome, r.reason) for r in reports] == [("done", "said goodbye")]
    assert hooks.log == [("hangup",)]
    await lk.aclose()


async def test_gemini_thought_signature_chunks_pass_through(tmp_path):
    """Offline half of open item O2: chunks shaped as the Google plugin sends them for Gemini 3 (a function call with
    provider extras, a text part carrying a thought signature) and a developer-role message survive the wrapper."""
    agent = JobAgent(_call(tmp_path))
    signed_call = ChatChunk(id="g", delta=ChoiceDelta(role="assistant", tool_calls=[FunctionToolCall(
        name="set_price", arguments='{"price": 900}', call_id="function_call_1",
        extra={"google": {"thought_signature": "c2lnbmF0dXJl"}})]))
    signed_text = ChatChunk(id="g", delta=ChoiceDelta(role="assistant", content="Noted. ",
                                                       extra={"google": {"thought_signature": "dGV4dA=="}}))
    out = [c async for c in agent.spoken_stream(_source([signed_text, signed_call]))]
    assert signed_call in out and next(c for c in out if c is signed_call).delta.tool_calls[0].extra == {
        "google": {"thought_signature": "c2lnbmF0dXJl"}}
    extras = [c for c in out if isinstance(c, ChatChunk) and c.delta and c.delta.extra]
    assert [c.delta.extra for c in extras] == [{"google": {"thought_signature": "dGV4dA=="}}]
    assert extras[0].delta.content is None  # the text itself goes on filtered, as a sentence
    assert "Noted." in out

    s = _call(tmp_path)
    lk, agent, fake, _shown = await _start(s, [(0, [text("Hello.")])])
    ctx = agent.chat_ctx.copy()
    ctx.add_message(role="developer", content="Nobody has spoken yet. Open the call.")
    await agent.update_chat_ctx(ctx)
    lk.generate_reply()
    await settle(60)
    roles = [(i.role, i.text_content) for i in fake.requests[0][0].items if i.type == "message"]
    assert ("developer", "Nobody has spoken yet. Open the call.") in roles
    await lk.aclose()


async def test_agent_speaking_called_per_sentence(tmp_path):
    job = FakeJob()
    s = _call(tmp_path, job)
    lk, _agent, _fake, _shown = await _start(s, [(0, [text("Hello there. How "), text("are you?")])])
    await lk.run(user_input="Hi.")
    assert job.speaking_lines == ["Hello there.", "How are you?"]
    assert job.said_lines == []  # facts only from what was played, which the bridge reports (call 20261214-073014)
    await lk.aclose()


# --- open item O1: the "Okay." while a turn's tools run (spec 011 T039, research R16)

class CountingJob(FakeJob):
    def __init__(self, ack):
        super().__init__(ack=ack)
        self.ack_asks: list[list[str]] = []

    def acknowledgement(self, tools, call_over):
        self.ack_asks.append(list(tools))
        return super().acknowledgement(tools, call_over)


_PRICE_TURN = [(0, [call("set_price", {"price": 500})]), (0.3, [text("Great, noted.")])]  # follow-up arrives late


@pytest.mark.parametrize("delay", [0.3, 0.0])
async def test_okay_plays_before_follow_up_reply(tmp_path, delay):
    job = CountingJob(ack="Okay.")
    turn = [_PRICE_TURN[0], (delay, _PRICE_TURN[1][1])]
    lk, _agent, _fake, shown = await _start(_call(tmp_path, job), turn)
    await lk.run(user_input="Biryani is 500 rupees.")
    assert [seg.strip() for seg in shown.segments()] == ["Okay.", "Great, noted."]
    assert job.ack_asks == [["set_price"]]  # asked once, with the step's tool names
    await lk.aclose()


async def test_okay_not_added_to_chat_ctx(tmp_path):
    lk, _agent, fake, _shown = await _start(_call(tmp_path, CountingJob(ack="Okay.")), list(_PRICE_TURN))
    await lk.run(user_input="Biryani is 500 rupees.")
    assert _assistant_texts(lk) == ["Great, noted."]
    assert all("Okay." not in str(item) for item in fake.requests[1][0].items)  # the follow-up request
    await lk.aclose()


async def test_ack_off_setting_disables_okay(tmp_path):
    job = CountingJob(ack="Okay.")
    call_session = _call(tmp_path, job)
    agent = build_agent(call_session, Settings(acknowledge="off"))
    fake = ScriptedLLM(list(_PRICE_TURN))
    lk = AgentSession(llm=fake, max_tool_steps=10)
    await lk.start(agent)
    shown = TextCapture()
    lk.output.transcription = shown
    await lk.run(user_input="Biryani is 500 rupees.")
    assert [seg.strip() for seg in shown.segments()] == ["Great, noted."]
    assert job.ack_asks == []  # the policy is not even asked, as on the Pipecat head with ORDER_AGENT_ACK=off
    assert build_agent(call_session, Settings())._acknowledge is True  # on by default, like the Pipecat head
    await lk.aclose()


# --- preemptive generation: LiveKit may run llm_node before the caller's turn is final, then discard it

async def _collect(stream):
    return [c async for c in stream]


async def test_preemptive_generation_has_no_effect_until_the_callers_turn_is_committed(tmp_path):
    job = FakeJob()
    agent = JobAgent(_call(tmp_path, job))
    ctx = ChatContext.empty()
    early = ctx.add_message(role="user", content="Biryani is 900.")
    gate = agent.commit_gate(ctx)
    assert gate is not None  # the caller's line is not in the conversation yet: this run is speculative
    task = asyncio.ensure_future(_collect(agent.spoken_stream(_source([text("Noted. Goodbye now.")]), gate=gate)))
    await settle()
    assert job.speaking_lines == [] and not task.done()  # nothing spoken, noted or ended yet
    agent.caller_line_committed(early.id)
    out = await task
    assert job.speaking_lines == ["Noted.", "Goodbye now."] and "Noted." in out
    assert agent.commit_gate(ctx) is None  # now committed: a later run on it is not speculative

    job2 = FakeJob()
    agent2 = JobAgent(_call(tmp_path, job2))
    ctx2 = ChatContext.empty()
    ctx2.add_message(role="user", content="Biryani is nine hundred.")
    task = asyncio.ensure_future(_collect(agent2.spoken_stream(_source([text("Noted. Goodbye now.")]),
                                                              gate=agent2.commit_gate(ctx2))))
    await settle()
    task.cancel()  # LiveKit discards the preemptive run (the caller kept talking)
    await asyncio.gather(task, return_exceptions=True)
    assert job2.speaking_lines == []


async def test_follow_up_step_sees_tools_added_by_the_round(tmp_path):
    lk, _agent, fake, _shown = await _start(_call(tmp_path), [
        (0, [call("set_price", {"price": 500})]), (0, [call("plan_order", {}, "call-2")]), (0, [text("Planned.")])])
    await lk.run(user_input="Biryani is 500.")
    assert "plan_order" not in fake.requests[0][1]
    assert "plan_order" in fake.requests[1][1]  # same turn: the reply to the price already has plan_order
    assert [c for c, _ in _call_log(_agent)] == ["set_price", "plan_order"]  # and calling it works
    await lk.aclose()


def _call_log(agent):
    return agent._call.job.calls


# --- batch 5 review: a chunk with text and tool calls; our own LLM stage time


async def test_chunk_with_text_and_tool_calls_records_the_tool_names(tmp_path):
    agent = JobAgent(_call(tmp_path))
    both = ChatChunk(id="c", delta=ChoiceDelta(role="assistant", content="One moment.", tool_calls=[
        FunctionToolCall(name="set_price", arguments="{}", call_id="call-1")]))
    out = await _collect(agent.spoken_stream(_source([both])))
    assert agent._step_calls == ["set_price"]
    assert any(isinstance(c, ChatChunk) and c.delta.tool_calls for c in out)  # the tool call still passes


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


async def _timed(clock, chunks):
    for at, chunk in chunks:
        clock.now = at
        yield chunk


async def test_llm_stage_without_a_gate_is_first_text_minus_node_start(tmp_path):
    agent = JobAgent(_call(tmp_path))
    agent._clock = clock = _Clock()
    ctx = ChatContext.empty()
    line = ctx.add_message(role="user", content="Biryani is 900.")
    agent.caller_line_committed(line.id)
    clock.now = 10.0
    stream = agent.timed_stream(ctx, _timed(clock, [(10.4, call("set_price", {"price": 900})),
                                                   (11.5, text("Noted.")), (12.0, text(" Thanks."))]))
    await _collect(stream)
    assert agent.llm_stage_secs(line.id) == pytest.approx(1.5)  # the first text, not the tool chunk


async def test_llm_stage_excludes_time_held_at_the_commit_gate(tmp_path):
    agent = JobAgent(_call(tmp_path))
    agent._clock = clock = _Clock()
    ctx = ChatContext.empty()
    line = ctx.add_message(role="user", content="Biryani is 900.")
    clock.now = 10.0  # a preemptive run starts before the caller's turn is final
    gate_source = asyncio.Queue()

    async def source():
        while (item := await gate_source.get()) is not None:
            clock.now = item[0]
            yield item[1]

    task = asyncio.ensure_future(_collect(agent.timed_stream(ctx, source())))
    gate_source.put_nowait((10.6, text("Noted.")))  # the LLM answers before the turn is committed
    await settle()
    clock.now = 12.0
    agent.caller_line_committed(line.id)  # endpointing ends: LiveKit commits the line at 12.0
    gate_source.put_nowait(None)
    await task
    assert agent.llm_stage_secs(line.id) == 0.0  # the LLM was ready before the commit: no LLM wait

    agent2 = JobAgent(_call(tmp_path))
    agent2._clock = clock
    ctx2 = ChatContext.empty()
    line2 = ctx2.add_message(role="user", content="Raita is 150.")
    clock.now = 20.0
    queue2 = asyncio.Queue()

    async def source2():
        while (item := await queue2.get()) is not None:
            clock.now = item[0]
            yield item[1]

    task = asyncio.ensure_future(_collect(agent2.timed_stream(ctx2, source2())))
    await settle()
    clock.now = 21.0
    agent2.caller_line_committed(line2.id)
    queue2.put_nowait((22.25, text("Noted.")))
    queue2.put_nowait(None)
    await task
    assert agent2.llm_stage_secs(line2.id) == pytest.approx(1.25)  # from the commit, not from the node start


async def test_llm_stage_is_kept_for_the_first_step_of_a_turn_only(tmp_path):
    agent = JobAgent(_call(tmp_path))
    agent._clock = clock = _Clock()
    ctx = ChatContext.empty()
    line = ctx.add_message(role="user", content="Biryani is 900.")
    agent.caller_line_committed(line.id)
    clock.now = 0.0
    await _collect(agent.timed_stream(ctx, _timed(clock, [(1.0, text("Noted."))])))
    clock.now = 5.0
    await _collect(agent.timed_stream(ctx, _timed(clock, [(9.0, text("Anything else?"))])))
    assert agent.llm_stage_secs(line.id) == pytest.approx(1.0)
    assert agent.llm_stage_secs("unknown") is None


async def test_connecting_the_caller_with_a_person_cannot_be_interrupted(tmp_path):
    """Spec 012 T026: an interrupted tool would be cancelled while a staff phone rings."""
    from order_agent.controller.tools import HAND_OVER

    agent = JobAgent(CallSession(FakeJob(), reports_dir=tmp_path, now=NOW), acknowledge=False)
    log = []
    ctx = SimpleNamespace(function_call=SimpleNamespace(name=HAND_OVER, arguments="{}"),
                          speech_handle=SimpleNamespace(interrupted=False),
                          disallow_interruptions=lambda: log.append("held"))
    assert await agent._tool_ready(ctx) is True and log == ["held"]
    ctx.function_call.name = "set_price"
    assert await agent._tool_ready(ctx) is True and log == ["held"]
