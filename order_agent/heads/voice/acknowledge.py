"""Speak the controller's short "Okay." as soon as a turn starts with a tool call (2026-12-06).

The words and when to say them are the controller's (controller/acknowledge.py); this only queues the frame to the
TTS, the pattern Pipecat's function-calling examples use, so it is spoken while the tools run and the model is asked
again.
"""

from pipecat.frames.frames import TTSSpeakFrame

from order_agent.controller import CallController
from order_agent.heads.voice.failover import member_llms


def attach_acknowledgement(llm, tts, controller: CallController) -> None:
    async def on_function_calls_started(_service, function_calls) -> None:
        text = controller.acknowledgement([getattr(c, "function_name", "") for c in function_calls])
        if text:
            await tts.queue_frame(TTSSpeakFrame(text))

    for service in member_llms(llm):  # with a backup LLM, each one in the switcher (the switcher has no such event)
        service.add_event_handler("on_function_calls_started", on_function_calls_started)
