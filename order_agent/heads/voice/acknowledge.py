"""Speak the controller's short "Okay." as soon as a turn starts with a tool call (2026-12-06).

The words and when to say them are the restaurant job's (jobs/restaurant_order/acknowledge.py); this only queues the frame to the
TTS, the pattern Pipecat's function-calling examples use, so it is spoken while the tools run and the model is asked
again.
"""

from pipecat.frames.frames import TTSSpeakFrame

from order_agent.jobs.restaurant_order.call import CallController
from order_agent.heads.voice.failover import member_llms


def attach_acknowledgement(llm, tts, controller: CallController) -> None:
    async def on_function_calls_started(_service, function_calls) -> None:
        text = controller.acknowledgement([getattr(c, "function_name", "") for c in function_calls])
        if text:
            # Not written to the LLM context: a context-writing TTSSpeakFrame ends with LLMAssistantPushAggregationFrame,
            # which closed the assistant turn the model's reply belonged to, so the reply was dropped (2026-12-07).
            await tts.queue_frame(TTSSpeakFrame(text, append_to_context=False))

    for service in member_llms(llm):  # with a backup LLM, each one in the switcher (the switcher has no such event)
        service.add_event_handler("on_function_calls_started", on_function_calls_started)
