"""One reply from whichever of several LLMs answers first.

Gemini's free tier is uneven: the same request took 1 to 5 s on both models on 2026-12-14, and Saif's calls 162227 and
163124 ended on it. LiveKit's FallbackAdapter drops the slow model before it asks the next one, so two slow models in a
row are a lost call. Here the first model keeps going: the next one is asked as well when nothing has come for
``hedge_secs`` (or at once when a model fails), and the first to say something is used. The order is the same for every
request. Only when every model has failed, or said nothing for ``limit_secs``, does the request fail.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterable
from typing import Any

from livekit.agents import APIConnectionError, APIConnectOptions, APITimeoutError, llm
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS
from loguru import logger

_DONE = object()


class HedgedLLM(llm.LLM):
    def __init__(self, models: list[llm.LLM], *, hedge_secs: float, limit_secs: float) -> None:
        super().__init__()
        if not models:
            raise ValueError("at least one LLM is needed")
        self.models = models
        self.hedge_secs = hedge_secs
        self.limit_secs = limit_secs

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

    async def _ask(self, index: int, out: asyncio.Queue) -> None:
        """One model's chunks, then _DONE or its error. Its first words or tool call must come within the limit."""
        limit = self._hedged.limit_secs
        try:
            async with asyncio.timeout(limit) as waiting:
                async with self._hedged.models[index].chat(
                    chat_ctx=self._chat_ctx, tools=self._tools,
                    conn_options=APIConnectOptions(max_retry=0, timeout=limit), **self._options,
                ) as stream:
                    async for chunk in stream:
                        if chunk.has_response():
                            waiting.reschedule(None)
                        out.put_nowait((index, chunk))
            out.put_nowait((index, _DONE))
        except TimeoutError:
            out.put_nowait((index, APITimeoutError(f"no reply in {limit:g} s")))
        except Exception as error:  # noqa: BLE001 - any failure is this model's, the next one is asked
            out.put_nowait((index, error))

    async def _run(self) -> None:
        models = self._hedged.models
        out: asyncio.Queue = asyncio.Queue()
        running: dict[int, asyncio.Task] = {}
        early: dict[int, list[llm.ChatChunk]] = {}
        errors: list[str] = []
        winner: int | None = None

        def ask_next(why: str = "") -> None:
            index = len(early)
            early[index] = []
            if why:
                logger.warning(f"{why}; asking {models[index].model} as well")
            running[index] = asyncio.create_task(self._ask(index, out))

        ask_next()
        try:
            while True:
                more = winner is None and len(early) < len(models)
                try:
                    index, item = await asyncio.wait_for(out.get(), self._hedged.hedge_secs if more else None)
                except TimeoutError:
                    ask_next(f"No reply from {models[len(early) - 1].model} in {self._hedged.hedge_secs:g} s")
                    continue
                if winner is not None and index != winner:
                    continue
                if isinstance(item, Exception):
                    if winner is not None:
                        raise item  # part of its reply is already out: the other model cannot take over
                    running.pop(index)
                    errors.append(f"{models[index].model}: {item!r}"[:200])
                    if more:
                        ask_next(f"{models[index].model} failed ({type(item).__name__})")
                    elif not running:
                        raise APIConnectionError("every model failed: " + "; ".join(errors))
                    continue
                if winner is None and (item is _DONE or item.has_response()):
                    winner = index
                    for other, task in running.items():
                        if other != winner:
                            task.cancel()
                    for chunk in early[winner]:
                        self._event_ch.send_nowait(chunk)
                if item is _DONE:
                    return
                if winner is None:
                    early[index].append(item)
                else:
                    self._event_ch.send_nowait(item)
        finally:
            for task in running.values():
                task.cancel()
            await asyncio.gather(*running.values(), return_exceptions=True)

    async def _metrics_monitor_task(self, event_aiter: AsyncIterable[llm.ChatChunk]) -> None:
        async for _ in event_aiter:  # each model reports its own metrics
            pass
