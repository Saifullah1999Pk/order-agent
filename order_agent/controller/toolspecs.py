"""LLM-visible tool definitions, free of any framework type.

A head turns these into its own schema objects (for Pipecat, FunctionSchema). Each job declares its own
(the restaurant job's are in jobs/restaurant_order/toolspecs.py).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    properties: dict  # JSON-schema property map
    required: list[str]
