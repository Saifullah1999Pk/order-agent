"""Spec 004 T4 (G1): eval text turns (RTVI send-text) reach the controller as restaurant speech."""

import inspect

from order_agent.heads.voice import pipeline
from order_agent.heads.voice.listener import RestaurantTextObserver
from pipecat.frames.frames import TextFrame
from pipecat.observers.base_observer import FramePushed
from pipecat.processors.frame_processor import FrameDirection
from pipecat.processors.frameworks.rtvi import RTVISendTextFrame


class FakeController:
    def __init__(self):
        self.log = []

    def restaurant_spoke(self, text=None):
        self.log.append(("restaurant_spoke", text))


def _pushed(frame, direction=FrameDirection.DOWNSTREAM):
    return FramePushed(source=None, destination=None, frame=frame, direction=direction, timestamp=0)


async def test_send_text_reaches_controller():
    c = FakeController()
    await RestaurantTextObserver(c).on_push_frame(_pushed(RTVISendTextFrame(msg_id="1", text="Rs 2700")))
    assert c.log == [("restaurant_spoke", "Rs 2700")]


async def test_other_frames_ignored():
    c = FakeController()
    await RestaurantTextObserver(c).on_push_frame(_pushed(TextFrame("hi")))
    assert c.log == []


def test_pipeline_attaches_listener():
    assert "observers=[RestaurantTextObserver(controller), latency_observer()]" in inspect.getsource(pipeline.run_call)
