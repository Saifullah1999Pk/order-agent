"""Turn-latency lines on LiveKit in the Pipecat head's format (spec 011 T045, research R15, FR-009)."""

import pytest
from livekit import rtc
from livekit.agents.llm import ChatMessage
from livekit.agents.voice.events import ConversationItemAddedEvent
from loguru import logger

from order_agent.heads.livekit import latency as lk_latency
from order_agent.heads.livekit.latency import PART_RE, LatencyLogger
from order_agent.heads.voice import latency as voice_latency


@pytest.fixture
def lines():
    out: list[str] = []
    sink = logger.add(lambda m: out.append(m.record["message"]), format="{message}", level="DEBUG")
    yield out
    logger.remove(sink)


def _feed(*messages):
    session = rtc.EventEmitter()
    LatencyLogger().attach(session)
    for message in messages:
        session.emit("conversation_item_added", ConversationItemAddedEvent(item=message))


USER = ChatMessage(role="user", content=["Biryani is 900."],
                   metrics={"end_of_turn_delay": 0.52, "transcription_delay": 0.31})
AGENT = ChatMessage(role="assistant", content=["Noted."],
                    metrics={"e2e_latency": 1.234, "llm_node_ttft": 0.8, "tts_node_ttfb": 0.4})


def test_turn_latency_line_parsed_by_turn_latencies(lines):
    assert lk_latency.LINE == voice_latency.LINE  # one format, so turn_latencies reads both stacks' logs
    _feed(USER, AGENT, ChatMessage(role="assistant", content=["No metrics (text mode)."]))
    log = "\n".join(lines)
    assert "Turn latency: 1.23s" in log
    assert voice_latency.turn_latencies(log) == [1.23]  # a turn without e2e latency logs nothing


def test_part_line_has_four_stages(lines):
    _feed(USER, AGENT)
    (part,) = [line for line in lines if line.startswith("Turn latency part:")]
    assert part == "Turn latency part: EOU 0.52s, STT 0.31s, LLM TTFT 0.80s, TTS TTFB 0.40s"
    assert PART_RE.search(part).groups() == ("0.52", "0.31", "0.80", "0.40")
    lines.clear()
    _feed(AGENT)  # the user message's stages are unknown (e.g. the opening line)
    (part,) = [line for line in lines if line.startswith("Turn latency part:")]
    assert part == "Turn latency part: EOU n/a, STT n/a, LLM TTFT 0.80s, TTS TTFB 0.40s"


def test_llm_stage_comes_from_the_agent_when_given(lines):
    stages = {}
    session = rtc.EventEmitter()
    LatencyLogger(llm_stage=stages.get).attach(session)
    user = ChatMessage(role="user", content=["Biryani is 900."], metrics={"end_of_turn_delay": 0.52})
    stages[user.id] = 0.25
    session.emit("conversation_item_added", ConversationItemAddedEvent(item=user))
    session.emit("conversation_item_added", ConversationItemAddedEvent(item=AGENT))
    (part,) = [line for line in lines if line.startswith("Turn latency part:")]
    assert "LLM TTFT 0.25s" in part  # not LiveKit's 0.80 s, which includes time held for endpointing
    lines.clear()
    session.emit("conversation_item_added", ConversationItemAddedEvent(item=ChatMessage(
        role="user", content=["Raita?"], metrics={})))
    session.emit("conversation_item_added", ConversationItemAddedEvent(item=AGENT))
    (part,) = [line for line in lines if line.startswith("Turn latency part:")]
    assert "LLM TTFT n/a" in part  # unknown for this turn: never LiveKit's double-counted figure


# What the caller waits for until they hear anything, the "Okay." included (2026-12-27: e2e_latency counts only the
# model's reply, so a short "Okay." said while the tools run did not show).
def test_first_words_after_the_caller_stops_include_a_short_okay(lines):
    from livekit.agents.voice.events import AgentStateChangedEvent, UserStateChangedEvent

    session = rtc.EventEmitter()
    LatencyLogger().attach(session)
    session.emit("user_state_changed", UserStateChangedEvent(old_state="listening", new_state="speaking", created_at=9.0))
    session.emit("user_state_changed", UserStateChangedEvent(old_state="speaking", new_state="listening", created_at=10.0))
    session.emit("agent_state_changed", AgentStateChangedEvent(old_state="listening", new_state="thinking", created_at=10.5))
    session.emit("agent_state_changed", AgentStateChangedEvent(old_state="thinking", new_state="speaking", created_at=11.6))
    session.emit("agent_state_changed", AgentStateChangedEvent(old_state="speaking", new_state="thinking", created_at=12.0))
    session.emit("agent_state_changed", AgentStateChangedEvent(old_state="thinking", new_state="speaking", created_at=14.0))
    assert [line for line in lines if line.startswith("First words after")] == ["First words after: 1.60s"]


def test_first_words_count_from_the_callers_last_stop(lines):
    from livekit.agents.voice.events import AgentStateChangedEvent, UserStateChangedEvent

    session = rtc.EventEmitter()
    LatencyLogger().attach(session)
    session.emit("agent_state_changed", AgentStateChangedEvent(old_state="thinking", new_state="speaking", created_at=1.0))
    session.emit("user_state_changed", UserStateChangedEvent(old_state="speaking", new_state="listening", created_at=10.0))
    session.emit("user_state_changed", UserStateChangedEvent(old_state="listening", new_state="speaking", created_at=10.4))
    session.emit("user_state_changed", UserStateChangedEvent(old_state="speaking", new_state="listening", created_at=12.0))
    session.emit("agent_state_changed", AgentStateChangedEvent(old_state="thinking", new_state="speaking", created_at=12.9))
    assert [line for line in lines if line.startswith("First words after")] == ["First words after: 0.90s"]
