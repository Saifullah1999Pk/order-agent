"""voiceregress_calls.py's offline parts: the agent's turns, breaking and mending the recorder, finding its folder."""

from __future__ import annotations

import asyncio

import voiceregress_calls as vc


async def test_a_turn_is_over_when_the_agent_spoke_and_listens_again():
    turns = vc.Turns()
    turns.update("listening")
    turns.start_turn()
    waiting = asyncio.ensure_future(turns.finished(5.0))
    await asyncio.sleep(0)
    turns.update("thinking")
    await asyncio.sleep(0)
    assert not waiting.done()
    turns.update("speaking")
    await asyncio.sleep(0)
    assert not waiting.done()
    turns.update("listening")
    assert await waiting is True


async def test_listening_before_speaking_is_not_the_end_of_a_turn():
    turns = vc.Turns()
    turns.update("speaking")
    turns.update("listening")
    turns.start_turn()  # our next line: the agent's earlier speech does not count
    assert await turns.finished(0.05) is False


async def test_a_turn_that_never_comes_times_out():
    turns = vc.Turns()
    assert await turns.speaking(0.05) is False
    turns.update("speaking")
    assert await turns.speaking(0.05) is True


def test_a_broken_recorder_cannot_write_and_mending_keeps_what_was_written(tmp_path):
    (tmp_path / vc.EVENTS).write_text('{"a": 1}\n', encoding="utf-8")
    vc.break_recorder(tmp_path)
    try:
        with (tmp_path / vc.EVENTS).open("a", encoding="utf-8") as file:  # what the recorder does for each write
            file.write("lost\n")
        raise AssertionError("the write should have failed")
    except OSError:
        pass
    vc.mend_recorder(tmp_path)
    assert (tmp_path / vc.EVENTS).read_text(encoding="utf-8") == '{"a": 1}\n'
    assert not (tmp_path / vc.ASIDE).exists()


def test_the_recording_is_found_by_its_room(tmp_path):
    (tmp_path / "order-other-20261223-100000").mkdir()
    (tmp_path / "order-abc-20261223-100000").mkdir()
    (tmp_path / "order-abc-20261223-100000-2").mkdir()
    assert vc.recording_of(tmp_path, "order-abc").name == "order-abc-20261223-100000-2"
    assert vc.recording_of(tmp_path, "order-none") is None


def test_it_refuses_to_run_against_the_real_agent(monkeypatch, capsys):
    monkeypatch.delenv("ORDER_AGENT_LIVEKIT_NAME", raising=False)
    assert vc.main([]) == 2
    assert "order-agent-test" in capsys.readouterr().out
