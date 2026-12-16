"""ToolOutcome: what one tool call returns to the LLM, free of any framework type. A head adapts it itself.

The restaurant job's dispatcher (jobs/restaurant_order/dispatcher.py) moved out of here in spec 011.
"""

from dataclasses import dataclass


END_CALL = "end_call"  # every job's ending tool
HAND_OVER = "hand_over"  # a job's tool that connects the caller with a person; it takes as long as they take to answer


@dataclass(frozen=True)
class ToolOutcome:
    ok: bool
    message: str
    run_llm: bool = True  # False only for a successful end_call
    ended: bool = False  # True once the call has ended
    end: tuple[str, str] | None = None  # (outcome, reason): a successful ending in the job's own words (spec 011)

    def as_payload(self) -> dict:
        return {"ok": self.ok, "message": self.message}
