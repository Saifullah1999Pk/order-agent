# Contract: Job interface and head bindings

Fields and types: see data-model.md ("Job"). This file fixes the behaviour both heads rely on.

## Calls a head makes on CallSession (both heads)

| Head event | Pipecat source (today) | LiveKit source | CallSession call |
|---|---|---|---|
| channel up | `on_client_connected` | entrypoint after `session.start()` and the caller joined | `channel_opened()` |
| caller turn starts | `on_user_turn_started` | `user_state_changed` → `speaking`; in text mode, before each user item | `restaurant_spoke()` |
| caller line final | `on_user_turn_message_added` | `conversation_item_added` (role user) | `add_line("restaurant", text)` |
| agent generation starts | `on_assistant_turn_started` | `agent_state_changed` → `thinking` | `llm_turn_started()` |
| tools called | `on_function_calls_started` | first tool handler of a generation | `function_calls_started()`; `acknowledgement(names)` |
| tool call | FunctionSchema handler | raw-schema tool handler | `perform(name, args, reply)` |
| agent generation ends | `on_assistant_turn_stopped` | `speech_created` handle done: one call per generation step, rebuilt from `handle.chat_items` (text before each tool round, then the final text; `interrupted` from the final assistant message) | `llm_turn_ended(text, interrupted)` |
| sentence about to be spoken | `LLMTextProcessor` transform | `Agent.llm_node` wrapper, per sentence | generic filter (code, then phone) → `job.spoken_text()` → acknowledgement rewrite → once-lines → Pipecat: `agent_spoke()`; LiveKit: `agent_speaking()` (no fact taken yet) |
| words played to the caller | (not known; see `agent_spoke()`) | `conversation_item_added` (role assistant: only the played text, also after an interruption) | `agent_played()` per sentence; a tool call after a sentence in the same step waits for its playout and is not run if the caller cut it off |
| channel closed | `on_client_disconnected`, idle timeout | session `close` event / job shutdown callback | `drop()` |
| LLM failed for good | (n/a today) | session `error` (unrecoverable) | `say(job.unavailable_line)` then `drop("llm unavailable")` |

The head holds no conversation state beyond translating events (constitution I). LiveKit's per-generation rebuild is
what keeps the empty-reply nudge identical: a tool-only step followed by an empty follow-up is nudged on both stacks.

## Hooks a head provides (`CallHooks`)

- `inject(text)`: add a developer message to the LLM context and run the LLM once. LiveKit: append to the agent's
  chat context, `session.generate_reply()`.
- `hangup()`: send `job.result_message(report)` to the page while it is connected, then end the channel after queued
  speech. LiveKit: `send_text(..., topic="order-agent.call_result")`, `session.shutdown(drain=True)`,
  `ctx.delete_room()`.
- `goodbye_over()` (optional; LiveKit with audio only): returns once the goodbye has played, or was cut off, and
  nothing the caller said over it is still being recognised. With it, a goodbye the job says may be answered
  (`job.answerable_goodbye(outcome)`; the restaurant job's `not_ordered` ones) ends the call only then: "bye" over it
  ends the call, other words are answered, at most once per call. Without it (Pipecat, text mode) the call ends on
  the goodbye as before.

## Tool binding

`ToolSpec` → LiveKit `function_tool(handler, raw_schema={"name", "description", "parameters": {"type": "object",
"properties", "required"}})`. `ToolOutcome` → `ToolResult(json.dumps(outcome.as_payload()), reply_required=outcome.run_llm)` (the result goes
to the LLM as JSON text).
`tool_specs()` is re-read after each tool round; a change (e.g. `plan_order` appearing) is applied with
`agent.update_tools()`.
LiveKit: no reply (speech or tool calls) leaves while the caller is speaking or their words are still being recognised
(`heads/livekit/hold.py`; at most about 6 s).

## Guarantees to test

1. The restaurant job produces byte-identical prompts, tool specs and spoken-line decisions to today's
   `CallController` (existing tests, import paths only).
2. A job with `opening=None` never speaks before the caller.
3. `dispatch` never raises; an unknown tool is a refusal.
4. Once-lines are reported once; an ignored line (`on_said` → `False`) may be said again.
5. `job.spoken_text()` returning `""` means the sentence is neither spoken nor in the transcript nor in the context.

Added by spec 012: `Opening.line` (the opening's exact words; a head whose hooks have `say_line` says them without the LLM),
`Job.silence_line` (said before a line with nobody on it is hung up), and `ReachPerson`/`HandOver`, which a job may get through
the settings view as `reach_person` to connect the caller with a person.
