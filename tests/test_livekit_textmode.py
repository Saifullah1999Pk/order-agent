"""Text mode on LiveKit (spec 011 T057, research R10, SC-001): the restaurant job in an in-process AgentSession with
no room, STT or TTS, driven line by line, writing the same call report and a conversation.json in Pipecat's format.
Scripted fake LLM, no network."""

import json

from pipecat.evals.conversation import EvalConversation

from livekit_fakes import NOW, FakeJob, ScriptedLLM, call, text, written_reports
from order_agent.controller.session import CallSession
from order_agent.heads.livekit.textmode import TextCall
from order_agent.jobs.restaurant_order.call import CallController
from order_agent.model.brief import load_brief
from order_agent.model.report import CallReport

OPENING = "Hello, I would like to order two chicken biryani for delivery, please."


async def test_text_session_runs_restaurant_job_with_fake_llm_and_writes_report(tmp_path):
    brief = load_brief("evals/briefs/happy_path.yaml")
    controller = CallController(brief, reports_dir=tmp_path, now=NOW, opening_wait_secs=0.01)
    fake = ScriptedLLM([
        (0, [text(OPENING)]),  # the opening, after nobody spoke for opening_wait_secs
        (0, [call("end_call", {"outcome": "not_ordered", "reason": "the restaurant is closed"})]),
    ])
    tc = TextCall(controller, fake)
    await tc.start()

    first = await tc.next_turn(timeout=5)
    assert first is not None and first.text == OPENING
    tc.send("Sorry, we are closed today.")
    assert await tc.next_turn(timeout=5) is None  # end_call: the report is written and the call hangs up
    assert tc.ended
    await tc.close()

    reports = sorted(tmp_path.glob("[0-9]*-[0-9]*.json"))
    assert len(reports) == 1 and reports[0] == controller.report_path
    report = CallReport.model_validate_json(reports[0].read_text(encoding="utf-8"))
    assert report.outcome == "not_ordered"
    assert [(line.role, line.text) for line in report.transcript] == [
        ("agent", OPENING), ("restaurant", "Sorry, we are closed today.")]
    assert tc.conversation == [
        {"role": "assistant", "content": OPENING},
        {"role": "user", "content": "Sorry, we are closed today."},
        {"role": "tool_call", "name": "end_call",
         "arguments": {"outcome": "not_ordered", "reason": "the restaurant is closed"}, "cancelled": False},
    ]


async def test_conversation_json_matches_pipecat_format(tmp_path, monkeypatch):
    written_reports(monkeypatch)
    session = CallSession(FakeJob(), reports_dir=tmp_path, now=NOW)  # no opening: the caller speaks first
    fake = ScriptedLLM([
        (0, [call("set_price", {"price": 500})]), (0, [text("Great, noted.")]),
        (0, [text("No, thanks. That is all.")]),
    ])
    tc = TextCall(session, fake)
    await tc.start()
    tc.send("Hello. Biryani is 500 rupees.")
    assert (await tc.next_turn(timeout=5)).text == "Great, noted."
    tc.send("Anything else?")
    assert (await tc.next_turn(timeout=5)).text == "No, thanks. That is all."
    await tc.close()
    assert session.report.outcome == "call_dropped"  # the caller left: the job's dropped report

    expected = EvalConversation()  # what Pipecat's harness builds from the same events
    expected.add_user_message("Hello. Biryani is 500 rupees.")
    expected.add_tool_call("set_price", {"price": 500})
    expected.add_assistant_message("Great, noted.")
    expected.add_user_message("Anything else?")
    expected.add_assistant_message("No, thanks. That is all.")
    expected.end_bot_turn()
    assert json.dumps(tc.conversation, indent=2) == json.dumps(expected.messages, indent=2)


class _Persona:
    """A scripted simulated restaurant: one reply per agent turn; the last one hangs up."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.heard: list[tuple[str, bool]] = []

    async def reply(self, bot_text, bot_said_goodbye):
        from livekit_textsim import PersonaReply

        self.heard.append((bot_text, bot_said_goodbye))
        text, end = self.replies.pop(0)
        return PersonaReply(text, {"success": True, "reason": "done"} if end else None)


async def test_textsim_persona_answers_each_whole_turn_until_it_hangs_up(tmp_path, monkeypatch):
    from livekit_textsim import converse

    written_reports(monkeypatch)
    session = CallSession(FakeJob(), reports_dir=tmp_path, now=NOW)
    fake = ScriptedLLM([
        (0, [text("Hi, I want biryani.")]),  # answers the persona's first line
        (0, [call("set_price", {"price": 500})]), (0, [text("Great, noted. Goodbye.")]),
        (0, [text("Thanks.")]),  # the closing turn after the persona hangs up on its own line
    ])
    tc = TextCall(session, fake)
    await tc.start()
    tc.send("Karachi Kitchen, hello?")
    persona = _Persona([("Biryani is 500 rupees.", False), ("Bye now.", True)])
    log: list[str] = []
    ended = await converse(tc, persona, max_turns=10, max_duration_s=30, max_silence_s=5, log=log.append)
    await tc.close()
    assert ended == "end_call"
    assert persona.heard == [("Hi, I want biryani.", False), ("Great, noted. Goodbye.", True)]
    assert log[-1] == "persona: ended by end_call after 2 turn(s)"  # what run_suite's persona_hung_up reads
    assert tc.conversation[-1] == {"role": "assistant", "content": "Thanks."}


async def test_textsim_silence_ends_the_run(tmp_path, monkeypatch):
    from livekit_textsim import converse

    written_reports(monkeypatch)
    tc = TextCall(CallSession(FakeJob(), reports_dir=tmp_path, now=NOW), ScriptedLLM([]))
    await tc.start()  # no opening and nobody speaks
    log: list[str] = []
    assert await converse(tc, _Persona([]), max_turns=10, max_duration_s=30, max_silence_s=0.2, log=log.append) == "silence"
    await tc.close()


async def test_textsim_pipecat_persona_replies_through_its_own_pipeline(monkeypatch):
    """The persona's LLM (a fake Pipecat service here) runs in the harness's small pipeline and answers one turn."""
    from types import SimpleNamespace

    from pipecat.frames.frames import LLMContextFrame, LLMFullResponseEndFrame, LLMFullResponseStartFrame, LLMTextFrame
    from pipecat.services.llm_service import LLMService

    import livekit_textsim

    class FakePersonaLLM(LLMService):
        def __init__(self):
            super().__init__()
            self.contexts = []

        async def process_frame(self, frame, direction):
            await super().process_frame(frame, direction)
            if isinstance(frame, LLMContextFrame):
                self.contexts.append([dict(m) for m in frame.context.get_messages()])
                await self.push_frame(LLMFullResponseStartFrame())
                await self.push_frame(LLMTextFrame("Biryani is "))
                await self.push_frame(LLMTextFrame("900 rupees."))
                await self.push_frame(LLMFullResponseEndFrame())
            else:
                await self.push_frame(frame, direction)

    fake = FakePersonaLLM()
    monkeypatch.setattr("pipecat.evals.services.llm_service_from_config", lambda config, where: fake)
    scenario = SimpleNamespace(persona="Bilal at Karachi Kitchen.", goal="Take the order.", simulator={})
    persona = livekit_textsim.PipecatPersona(scenario, log=lambda _line: None)
    await persona.start()
    try:
        reply = await persona.reply("How much is the biryani?", False)
    finally:
        await persona.close()
    assert reply.text == "Biryani is 900 rupees." and reply.end_call is None
    assert fake.contexts[0][-1] == {"role": "user", "content": "How much is the biryani?"}
    assert "Bilal at Karachi Kitchen." in persona.persona.instruction


async def test_text_session_uses_the_live_heads_llm_connection_options(tmp_path, monkeypatch):
    """Review I-1: no LiveKit LLM retries on top of google-genai's, and the same 12 s per request, as a live call."""
    from order_agent.heads.livekit.session_factory import LLM_CONN_OPTIONS

    written_reports(monkeypatch)

    tc = TextCall(CallSession(FakeJob(), reports_dir=tmp_path, now=NOW), ScriptedLLM([]))
    await tc.start()
    try:
        opts = tc.session.conn_options.llm_conn_options
        assert opts.max_retry == 0 and opts.timeout == LLM_CONN_OPTIONS.timeout == 12.0
    finally:
        await tc.close()


async def test_okay_then_the_reply_keep_the_order_things_happened_in(tmp_path, monkeypatch):
    """Review minor: the "Okay." (a say() during the tool round) and the reply after it, with the tool call, come out
    as Pipecat's harness records the same events in the order they happened."""
    written_reports(monkeypatch)
    session = CallSession(FakeJob(ack="Okay."), reports_dir=tmp_path, now=NOW)
    fake = ScriptedLLM([
        (0, [text("Let me note that."), call("set_price", {"price": 500})]),
        (0.2, [text("Great, noted.")]),  # the follow-up arrives after the "Okay." has been said
    ])
    tc = TextCall(session, fake, acknowledge=True)
    await tc.start()
    tc.send("Biryani is 500 rupees.")
    turn = await tc.next_turn(timeout=5)
    assert turn.text == "Let me note that. Okay. Great, noted."
    assert turn.tool_calls == [("set_price", {"price": 500})]
    await tc.close()

    expected = EvalConversation()
    expected.add_user_message("Biryani is 500 rupees.")
    expected.add_assistant_message("Let me note that.")
    expected.add_tool_call("set_price", {"price": 500})
    expected.add_assistant_message("Okay.")
    expected.add_assistant_message("Great, noted.")
    expected.end_bot_turn()
    assert tc.conversation == expected.messages


async def test_textsim_closes_the_text_call_once(tmp_path, monkeypatch):
    """Review minor: run() closes the text call in one place, however the run ends."""
    import argparse

    import livekit_textsim

    closes = []

    class FakeTextCall:
        ended = False
        conversation: list = []
        session = None

        def __init__(self, *args, **kwargs):
            pass

        async def start(self):
            pass

        async def close(self):
            closes.append(True)
            self.ended = True

    class FakePersona:
        def __init__(self, *args):
            pass

        async def start(self):
            pass

        async def close(self):
            pass

    async def fake_converse(*args, **kwargs):
        return "end_call"

    async def fake_judge(*args):
        return {"succeeded": True, "reason": "ok", "error": None, "failure_kind": None, "metrics": []}

    async def fake_model(settings):
        return "gemini-test"

    from types import SimpleNamespace

    scenario = SimpleNamespace(max_turns=3, max_duration_s=10, max_silence_s=5, metrics=[])
    monkeypatch.setattr("pipecat.evals.scenario.EvalScenarioFile.load", lambda path: [scenario])
    monkeypatch.setattr("order_agent.evaltools.eval_config.apply_eval_configs", lambda sc, sim, judge: sc)
    monkeypatch.setattr("order_agent.heads.livekit.textmode.TextCall", FakeTextCall)
    monkeypatch.setattr("order_agent.heads.livekit.session_factory.choose_model", fake_model)
    monkeypatch.setattr("order_agent.heads.livekit.session_factory.build_llm", lambda settings, model: object())
    monkeypatch.setattr(livekit_textsim, "PipecatPersona", FakePersona)
    monkeypatch.setattr(livekit_textsim, "converse", fake_converse)
    monkeypatch.setattr(livekit_textsim, "judge_conversation", fake_judge)
    monkeypatch.setattr(livekit_textsim, "_log_llm_usage", lambda session: None)
    monkeypatch.setenv("ORDER_BRIEF", "evals/briefs/happy_path.yaml")
    args = argparse.Namespace(scenario="x.yaml", out=str(tmp_path), simulator=None, judge=None)
    assert await livekit_textsim.run(args) == 0
    assert closes == [True]
    assert json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))["succeeded"] is True


async def test_scripted_caller_lines_mode(tmp_path, monkeypatch):
    """T084: the harness plays fixed caller lines for a chosen job and choice (no persona, no judge), then the job's
    report is written into --out with conversation.json, eval.log and result.json."""
    import argparse

    import pytest

    import livekit_textsim
    from order_agent.config import Settings
    from order_agent.jobs.help_line.report import HelpLineReport

    fake = ScriptedLLM([
        (0, [call("lookup_menu", {"query": "BBQ"})]), (0, [text("We have chicken tikka and malai boti.")]),
        (0, [call("lookup_menu", {"query": "malai boti"})]), (0, [text("Malai boti is 790 rupees.")]),
        (0, [call("lookup_menu", {"query": "sushi"})]), (0, [text("Sorry, sushi is not on the menu.")]),
        (0, [text("Thank you for calling Bundu Khan. Goodbye."), call("end_call", {"reason": "the caller said goodbye"})]),
    ])

    async def fake_model(settings):
        return "gemini-test"

    monkeypatch.setattr("order_agent.config.load_settings", lambda: Settings())
    monkeypatch.setattr("order_agent.heads.livekit.session_factory.choose_model", fake_model)
    monkeypatch.setattr("order_agent.heads.livekit.session_factory.build_llm", lambda settings, model: fake)
    lines = "What BBQ do you have?|How much is the malai boti?|Do you have sushi?|Thanks, bye"
    args = livekit_textsim.build_parser().parse_args(
        ["--job", "help_line", "--choice", "bundu_khan", "--caller-lines", lines, "--out", str(tmp_path)])
    assert await livekit_textsim.run(args) == 0

    [path] = sorted(tmp_path.glob("[0-9]*-[0-9]*.json"))
    report = HelpLineReport.model_validate_json(path.read_text(encoding="utf-8"))
    assert report.outcome == "answered" and report.restaurant_id == "bundu_khan"
    assert [lk.query for lk in report.lookups] == ["BBQ", "malai boti", "sushi"]
    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert (result["job"], result["choice"], result["ended_by"]) == ("help_line", "bundu_khan", "bot")
    assert (result["outcome"], result["report"], result["error"]) == ("answered", path.name, None)
    conversation = json.loads((tmp_path / "conversation.json").read_text(encoding="utf-8"))
    assert [m["content"] for m in conversation if m["role"] == "user"] == lines.split("|")
    log = (tmp_path / "eval.log").read_text(encoding="utf-8")
    assert "caller: 'What BBQ do you have?'" in log and "bot: 'Malai boti is 790 rupees.'" in log

    parser = livekit_textsim.build_parser()
    for bad in (["--out", "x"], ["--caller-lines", "Hi", "--out", "x"], ["--scenario", "s.yaml"],
                ["--scenario", "s.yaml", "--caller-lines", "Hi", "--choice", "bundu_khan", "--out", "x"]):
        with pytest.raises(SystemExit):
            parser.parse_args(bad)
    assert isinstance(parser.parse_args(["--scenario", "s.yaml", "--out", "x"]), argparse.Namespace)
    assert parser.parse_args(["--job", "help_line", "--choice", "bundu_khan", "--caller-lines", "Hi"]).out is None


async def test_scripted_lines_for_talk_to_order_fill_a_cart(tmp_path, monkeypatch):
    """Spec 015 T011: the same mode runs a talk-to-order call; its cart accepts every order and result.json says what
    reached it."""
    import livekit_textsim
    from order_agent.config import Settings
    from order_agent.jobs.talk_to_order.report import TalkToOrderReport
    from order_agent.model.vertical import Catalogue

    read_back = "That's 2 medium Chicken Tikka and 1 Cola: 3050 PKR, plus 150 PKR delivery."
    fake = ScriptedLLM([
        (0, [text("Hi, I'm Demo Pizza's automated assistant. What would you like?")]),
        (0, [call("set_item", {"item": "chicken-tikka", "size": "medium", "quantity": 2})]),
        (0, [call("set_item", {"item": "cola-500ml", "quantity": 1})]),
        (0, [call("read_back", {})]),
        (0, [text(read_back + " Shall I add it to your cart?")]),
        (0, [call("submit_order", {})]),
        (0, [text("Done, it's in your cart.")]),
        (0, [text("Thank you for calling Demo Pizza. Goodbye!"), call("end_call", {"reason": "the customer is done"})]),
    ])

    async def fake_model(settings):
        return "gemini-test"

    monkeypatch.setattr(Catalogue, "is_open", lambda self, moment: True)  # the test does not depend on the hour
    monkeypatch.setattr("order_agent.config.load_settings", lambda: Settings())
    monkeypatch.setattr("order_agent.heads.livekit.session_factory.choose_model", fake_model)
    monkeypatch.setattr("order_agent.heads.livekit.session_factory.build_llm", lambda settings, model: fake)
    lines = "Two medium chicken tikkas and a coke, please.|Yes please.|No, that's all, bye."
    args = livekit_textsim.build_parser().parse_args(
        ["--job", "talk_to_order", "--choice", "demo_pizza", "--caller-lines", lines, "--out", str(tmp_path)])
    assert await livekit_textsim.run(args) == 0

    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert result["error"] is None and result["outcome"] == "ordered"
    # Changed test (reason): each item also carries its toppings since 2026-12-25 (FR-019), an empty list for none.
    assert [order["items"] for order in result["cart"]] == [[
        {"id": "chicken-tikka", "size": "medium", "quantity": 2, "toppings": []},
        {"id": "cola-500ml", "size": None, "quantity": 1, "toppings": []}]]
    [path] = sorted(tmp_path.glob("[0-9]*-[0-9]*.json"))
    report = TalkToOrderReport.model_validate_json(path.read_text(encoding="utf-8"))
    assert report.state == "added" and report.refused == []
