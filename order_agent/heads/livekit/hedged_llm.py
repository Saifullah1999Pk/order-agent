"""One reply from whichever of several LLMs answers first.

Gemini's free tier is uneven: the same request took 1 to 5 s on both models on 2026-12-14, and Saif's calls 162227 and
163124 ended on it. LiveKit's FallbackAdapter drops the slow model before it asks the next one, so two slow models in a
row are a lost call. Here the first model keeps going: the next one is asked as well when nothing has come for
``hedge_secs`` (or at once when a model fails), and the first to say something is used. The order is the same for every
request. A model that refused for now ("high demand", a rate limit) is asked again every ``retry_secs``: on 2026-12-14
both models refused within 2 s and were fine moments later. The request fails only when every model has failed, or
said nothing for ``limit_secs``. A reply counts once it has a whole sentence or a tool call: one that breaks off
before that (phone call 20261216-105406) is a refusal, and one that breaks off later ends there.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterable
from typing import Any

from livekit.agents import APIConnectionError, APIConnectOptions, APITimeoutError, llm
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS
from loguru import logger

from order_agent.heads.livekit.sentences import SentenceCutter

_DONE = object()


def _try_again(error: Exception) -> bool:
    """A refusal for now. LiveKit marks any error after the first chunk as not retryable; nothing was used, so here a
    busy or failing server (429, 5xx) may still be asked again."""
    status = getattr(error, "status_code", 0)
    return getattr(error, "retryable", False) or status == 429 or status >= 500


class HedgedLLM(llm.LLM):
    def __init__(self, models: list[llm.LLM], *, hedge_secs: float, limit_secs: float,
                 retry_secs: float = 1.0) -> None:
        super().__init__()
        if not models:
            raise ValueError("at least one LLM is needed")
        self.models = models
        self.hedge_secs = hedge_secs
        self.limit_secs = limit_secs
        self.retry_secs = retry_secs

    @property
    def model(self) -> str:
        return self.models[0].model

    @property
    def provider(self) -> str:
        return self.models[0].provider

    def chat(self, *, chat_ctx: llm.ChatContext, tools: list[llm.Tool] | None = None,
             conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS, **options: Any) -> llm.LLMStream:
        return _HedgedStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options, options=options)


class _HedgedStream(llm.LLMStream):
    def __init__(self, hedged: HedgedLLM, *, chat_ctx: llm.ChatContext, tools: list[llm.Tool],
                 conn_options: APIConnectOptions, options: dict[str, Any]) -> None:
        super().__init__(hedged, chat_ctx=chat_ctx, tools=tools, conn_options=conn_options)
        self._hedged = hedged
        self._options = options

    async def _ask(self, attempt: int, model: int, out: asyncio.Queue, limit: float) -> None:
        """One model's chunks, then _DONE or its error. Its first words or tool call must come within the limit."""
        try:
            async with asyncio.timeout(limit) as waiting:
                async with self._hedged.models[model].chat(
                    chat_ctx=self._chat_ctx, tools=self._tools,
                    conn_options=APIConnectOptions(max_retry=0, timeout=limit), **self._options,
                ) as stream:
                    async for chunk in stream:
                        if chunk.has_response():
                            waiting.reschedule(None)
                        out.put_nowait((attempt, chunk))
            out.put_nowait((attempt, _DONE))
        except TimeoutError:
            out.put_nowait((attempt, APITimeoutError(f"no reply in {limit:g} s")))
        except Exception as error:  # noqa: BLE001 - any failure is this model's, the next one is asked
            out.put_nowait((attempt, error))

    async def _run(self) -> None:
        models, hedge_secs = self._hedged.models, self._hedged.hedge_secs
        clock = asyncio.get_running_loop().time
        limit = self._hedged.limit_secs
        give_up_at = clock() + limit  # no new attempt after this, and none lasts much longer
        out: asyncio.Queue = asyncio.Queue()
        asked: list[int] = []  # the model of each attempt
        early: list[list[llm.ChatChunk]] = []  # what each attempt sent before it had a whole sentence or a tool call
        cutters: list[SentenceCutter] = []
        running: dict[int, asyncio.Task] = {}
        again: list[tuple[float, int]] = []  # (when, model): a model that refused is asked again
        errors: dict[int, str] = {}
        winner: int | None = None

        def ask(model: int, why: str = "") -> None:
            if why:
                logger.warning(f"{why}; asking {models[model].model}")
            attempt = len(asked)
            asked.append(model)
            early.append([])
            cutters.append(SentenceCutter())
            time_left = min(limit, give_up_at + hedge_secs - clock())
            running[attempt] = asyncio.create_task(self._ask(attempt, model, out, time_left))

        def usable(attempt: int, chunk: llm.ChatChunk) -> bool:
            """A whole sentence or a tool call. The agent speaks in sentences, so waiting for one costs no time."""
            delta = chunk.delta
            return delta is not None and bool(delta.tool_calls or cutters[attempt].push(delta.content or ""))

        ask(0)
        next_hedge = clock() + hedge_secs
        try:
            while True:
                unasked = len(set(asked)) < len(models)
                # One that has begun to answer needs no help, unless it breaks off.
                answering = any(chunk.has_response() for attempt in running for chunk in early[attempt])
                hedge = unasked and not answering
                due = [when for when, _ in again] + ([next_hedge] if hedge else [])
                try:
                    wait = max(0.0, min(due) - clock()) if winner is None and due else None
                    attempt, item = await asyncio.wait_for(out.get(), wait)
                except TimeoutError:
                    if hedge and clock() >= next_hedge:
                        ask(len(set(asked)), f"No reply from {models[asked[-1]].model} in {hedge_secs:g} s")
                        next_hedge = clock() + hedge_secs
                    for when, model in [entry for entry in again if clock() >= entry[0]]:
                        again.remove((when, model))
                        ask(model, f"{models[model].model} refused before")
                    continue
                if winner is not None and attempt != winner:
                    continue
                if isinstance(item, Exception):
                    if winner is not None:
                        # Part of it is out (perhaps spoken, perhaps a tool call): asking again would repeat it.
                        logger.warning(f"{models[asked[attempt]].model} broke off its reply ({item!r})"[:200])
                        return
                    running.pop(attempt)
                    model = asked[attempt]
                    errors[model] = f"{models[model].model}: {item!r}"[:200]
                    if _try_again(item) and clock() + self._hedged.retry_secs < give_up_at:
                        again.append((clock() + self._hedged.retry_secs, model))
                    if unasked:
                        ask(len(set(asked)), f"{models[model].model} failed ({type(item).__name__})")
                        next_hedge = clock() + hedge_secs
                    elif not running and not again:
                        raise APIConnectionError("every model failed: " + "; ".join(errors.values()))
                    continue
                if winner is None and (item is _DONE or usable(attempt, item)):
                    winner = attempt
                    for other, task in running.items():
                        if other != winner:
                            task.cancel()
                    for chunk in early[winner]:
                        self._event_ch.send_nowait(chunk)
                if item is _DONE:
                    return
                if winner is None:
                    early[attempt].append(item)
                else:
                    self._event_ch.send_nowait(item)
        finally:
            for task in running.values():
                task.cancel()
            await asyncio.gather(*running.values(), return_exceptions=True)

    async def _metrics_monitor_task(self, event_aiter: AsyncIterable[llm.ChatChunk]) -> None:
        async for _ in event_aiter:  # each model reports its own metrics
            pass
