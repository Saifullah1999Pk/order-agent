"""Eval text turns reach the controller as restaurant speech (spec 004, G1).

In eval text mode the simulated restaurant's lines arrive as RTVI ``send-text``: Pipecat appends them to the
LLM context and pushes an ``RTVISendTextFrame``, without the user-aggregator turn events the bridge listens
for. Before this observer, the controller heard 0 restaurant lines in every eval call. In audio mode the
bridge's speech-to-text events still do the job; send-text only happens in text mode, so the two never both
fire for one turn. Thin by design: no state, no decisions.
"""

from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.processors.frame_processor import FrameDirection
from pipecat.processors.frameworks.rtvi import RTVISendTextFrame


class RestaurantTextObserver(BaseObserver):
    def __init__(self, controller, **kwargs):
        super().__init__(observe_every_push=False, **kwargs)
        self._controller = controller

    async def on_push_frame(self, data: FramePushed):
        frame = data.frame
        # Broadcast frames arrive as two siblings; read the downstream one (as EvalConversationObserver does).
        if getattr(frame, "broadcast_sibling_id", None) is not None and data.direction != FrameDirection.DOWNSTREAM:
            return
        if isinstance(frame, RTVISendTextFrame):
            self._controller.restaurant_spoke(frame.text)
