"""Head-neutral helpers live in heads/shared (spec 011 S1b); the old voice paths keep working."""

import subprocess
import sys

SHARED_MODULES = (
    "order_agent.heads.shared",
    "order_agent.heads.shared.call_slot",
    "order_agent.heads.shared.call_request",
    "order_agent.heads.shared.hearing",
    "order_agent.heads.shared.clauses",
    "order_agent.heads.shared.gemini_probe",
)


def test_shared_helpers_live_in_shared():
    from order_agent.heads.shared.call_request import brief_for_call, karachi_now, settings_brief
    from order_agent.heads.shared.call_slot import CALL_SLOT, CallSlot, run_in_slot
    from order_agent.heads.shared.clauses import split_clauses
    from order_agent.heads.shared.gemini_probe import make_probe
    from order_agent.heads.shared.hearing import echoes_hint, is_whisper_phantom, speech_text

    for obj in (brief_for_call, karachi_now, settings_brief, CallSlot, run_in_slot, split_clauses,
                make_probe, echoes_hint, is_whisper_phantom, speech_text):
        assert obj.__module__.startswith("order_agent.heads.shared"), obj
    assert type(CALL_SLOT).__module__.startswith("order_agent.heads.shared")


def test_restaurant_page_and_request_live_in_job():
    from order_agent.heads.shared import call_request as shared_request
    from order_agent.heads.voice import call_request as voice_request
    from order_agent.heads.voice import page_routes
    from order_agent.jobs.restaurant_order.page import restaurant_for_page
    from order_agent.jobs.restaurant_order.request import menu_request

    assert page_routes.restaurant_for_page is restaurant_for_page
    assert voice_request.menu_request is menu_request
    assert shared_request.menu_request is menu_request


def test_old_voice_paths_reexport_same_objects():
    from order_agent.heads.shared import call_request, call_slot, clauses, gemini_probe, hearing
    from order_agent.heads.voice import call_request as old_request
    from order_agent.heads.voice import call_slot as old_slot
    from order_agent.heads.voice import clause_tts, fast_stt, probe

    assert old_slot.CALL_SLOT is call_slot.CALL_SLOT
    assert old_slot.CallSlot is call_slot.CallSlot
    assert old_slot.run_in_slot is call_slot.run_in_slot
    assert old_request.karachi_now is call_request.karachi_now
    assert old_request.brief_for_call is call_request.brief_for_call
    assert old_request.settings_brief is call_request.settings_brief
    assert fast_stt.echoes_hint is hearing.echoes_hint
    assert fast_stt.is_whisper_phantom is hearing.is_whisper_phantom
    assert fast_stt.speech_text is hearing.speech_text
    assert clause_tts.split_clauses is clauses.split_clauses
    assert probe.make_probe is gemini_probe.make_probe


def test_shared_imports_no_voice_framework():
    code = (
        "import importlib, sys\n"
        f"for m in {SHARED_MODULES!r}: importlib.import_module(m)\n"
        "bad = [m for m in ('pipecat', 'livekit', 'fastapi') if m in sys.modules]\n"
        "assert not bad, bad\n"
    )
    result = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
