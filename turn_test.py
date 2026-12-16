"""Single-turn tests: ask the bot's real LLM for its next move at one moment of a call, and check it.

Why (research 2026-12-03: LiveKit's agent unit tests): checking a behaviour with a full simulated call costs ~15 bot
requests plus ~8.6k judge tokens and carries simulator and judge noise. One turn costs one request, with no simulator
and no judge: fast enough to check a prompt or rule change against the moments real calls went wrong.

The model sees what the real bot sees: the same system prompt, the same tools and the same model. The history is the
call so far: the restaurant's lines, the agent's lines, and (optionally) tool calls with their results. Only the LLM is
tested here; the rules engine has its own (offline) tests and the replay tools.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from order_agent.config import load_settings
from order_agent.jobs.restaurant_order.prompt import build_system_prompt
from order_agent.jobs.restaurant_order.toolspecs import TOOL_SPECS
from order_agent.model.brief import OrderBrief


@dataclass
class Turn:
    """What the bot did next: what it said and the tools it called."""

    text: str
    calls: list[tuple[str, dict]] = field(default_factory=list)
    content: object = None  # the model's own reply (keeps Gemini's thought signatures for the next request)

    def called(self, name: str) -> list[dict]:
        """The arguments of every call to this tool in the turn."""
        return [args for tool, args in self.calls if tool == name]


def _contents(history: list[tuple]):
    from google.genai import types

    out = []
    for entry in history:
        kind = entry[0]
        if kind == "restaurant":
            out.append(types.Content(role="user", parts=[types.Part(text=entry[1])]))
        elif kind == "agent":
            out.append(types.Content(role="model", parts=[types.Part(text=entry[1])]))
        elif kind == "call":  # ("call", tool, args, result_message)
            _, tool, args, result = entry
            # Injected history (not produced by the model in this request): Gemini 3 asks for a thought signature on
            # every replayed function call; Google documents this placeholder for calls added by the application.
            out.append(types.Content(role="model", parts=[types.Part(
                function_call=types.FunctionCall(name=tool, args=args), thought_signature=b"skip_thought_signature_validator",
            )]))
            out.append(types.Content(role="user", parts=[types.Part(function_response=types.FunctionResponse(name=tool, response={"result": result}))]))
        else:
            raise ValueError(f"unknown history entry {entry!r}")
    return out


def next_turn(brief: OrderBrief, history: list, *, model: str | None = None) -> Turn:
    """One request to the bot's LLM: its next text and tool calls after this history (tuples as in _contents, or
    google.genai Content objects, which are passed through unchanged)."""
    from google import genai
    from google.genai import types

    settings = load_settings()
    client = genai.Client(api_key=settings.google_api_key)
    tools = [types.Tool(function_declarations=[
        types.FunctionDeclaration(
            name=spec.name,
            description=spec.description,
            parameters_json_schema={"type": "object", "properties": spec.properties, "required": spec.required},
        )
        for spec in TOOL_SPECS
    ])]
    response = client.models.generate_content(
        model=model or settings.model,
        contents=[h for item in history for h in (_contents([item]) if isinstance(item, tuple) else [item])],
        config=types.GenerateContentConfig(system_instruction=build_system_prompt(brief), tools=tools),
    )
    text, calls = [], []
    for part in (response.candidates[0].content.parts or []) if response.candidates else []:
        if part.text:
            text.append(part.text)
        if part.function_call:
            calls.append((part.function_call.name, dict(part.function_call.args or {})))
    content = response.candidates[0].content if response.candidates else None
    return Turn(" ".join(t.strip() for t in text).strip(), calls, content)


@dataclass
class Response:
    """The bot's whole response to the last line: every tool call with its result, then what it said."""

    text: str
    calls: list[tuple[str, dict, bool, str]]  # (tool, args, ok, message)

    def called(self, name: str, ok: bool | None = None) -> list[dict]:
        return [args for tool, args, good, _ in self.calls if tool == name and (ok is None or good == ok)]


def respond(brief: OrderBrief, lines: list[tuple[str, str]], *, max_rounds: int = 4) -> Response:
    """The bot's full response to the last line, as in a live call: each round's tool calls run through the real
    controller (rules, grounding, refusals) and their results go back to the model, until it says something.

    `lines` is the call so far as ("restaurant" | "agent", text), and may hold ("tool", name, args) for a call the
    bot made earlier: it runs on the controller (so the cart and fees are as in the real call) and goes into the
    history with its real result. A few requests per call of this function."""
    import asyncio
    import tempfile
    from pathlib import Path

    from order_agent.jobs.restaurant_order.call import CallController

    with tempfile.TemporaryDirectory() as tmp:
        controller = CallController(brief, reports_dir=Path(tmp), now=brief.call_time)
        from google.genai import types

        history: list = []
        for entry in lines:
            if entry[0] == "tool":
                _, tool, args = entry
                outcome = asyncio.run(controller.perform(tool, args))
                history.append(("call", tool, args, outcome.message))
            else:
                controller.add_line(entry[0], entry[1])
                history.append(entry)
        done: list[tuple[str, dict, bool, str]] = []
        for _ in range(max_rounds):
            turn = next_turn(brief, history)
            if turn.calls:
                history.append(turn.content)  # the model's own parts, with their thought signatures
                results = []
                for tool, args in turn.calls:
                    outcome = asyncio.run(controller.perform(tool, args))
                    done.append((tool, args, outcome.ok, outcome.message))
                    results.append(types.Part(function_response=types.FunctionResponse(name=tool, response={"result": outcome.message})))
                history.append(types.Content(role="user", parts=results))
            if turn.text or not turn.calls:
                return Response(turn.text, done)
        return Response("", done)
