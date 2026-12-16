"""Characterization of today's restaurant call (spec 011, T002), pinned in
tests/data/parity/restaurant_job_snapshot.json, generated from the unchanged code.

What is pinned, all read from a live ``CallController`` (not from constants):
  * for every brief in ``briefs/`` and ``evals/briefs/`` and both ``restaurants/`` goals (menu mode): the
    controller's ``instructions``, ``tool_specs()``, ``nudge_text`` and ``opening_text`` (menu briefs also after an
    accepted ``plan_order``), plus ``stt_hint()``;
  * the module constants the heads and filters share (tool specs, nudge, opening and goodbye lines);
  * three scripted calls driven through the controller's public entry points, the ones the heads use
    (``channel_opened``, ``restaurant_spoke``, ``llm_turn_*``, ``perform``, ``acknowledgement``,
    ``after_acknowledgement``, ``SpokenTextGuard`` with the controller's callbacks, ``drop``): a fixed-list order that
    ends on the closing line, a menu-mode order, and a dropped call. Every injected line, tool outcome message, spoken
    sentence, hangup and report field (minus timestamps) is pinned.
Not pinned: timestamps, the LLM, audio, and anything outside the controller's public behaviour.

It passes on today's code and must stay green through the whole split into core and job: later tasks change only
where it imports from (reason "module moved"), never the snapshot.

Regenerate only on purpose: ``uv run python tests/test_jobs_parity.py --write``.
"""
import asyncio
import json
import sys
import tempfile
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from order_agent.jobs.restaurant_order.call import CallController
from order_agent.controller.nudge import MENU_NUDGE_TEXT, NUDGE_TEXT
from order_agent.jobs.restaurant_order.lines import SpokenTextGuard
from order_agent.jobs.restaurant_order.toolspecs import PLAN_ORDER_SPEC, TOOL_SPECS
from order_agent.heads.voice.fast_stt import stt_hint
from order_agent.jobs.restaurant_order.job import OPENING_TEXT
from order_agent.model.brief import load_brief
from order_agent.model.restaurant import brief_from_restaurant, load_restaurant
from order_agent.model.rules import MISMATCH_GOODBYE, NO_PRICES_GOODBYE, ORDER_GOODBYE, OVER_BUDGET_GOODBYE

ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT = ROOT / "tests" / "data" / "parity" / "restaurant_job_snapshot.json"
FIXED_NOW = datetime(2026, 12, 10, 19, 30)
D = Decimal
_TIME_KEYS = {"at", "started_at", "ended_at", "delivery_eta"}

_GOODBYE = tuple(ORDER_GOODBYE.replace("order. ", "order.|").split("|"))  # the closing line, sentence by sentence
MENU_HEARD = ("We have chicken tikka boti for 720, mutton seekh kabab for 850, naan for 60 and sweet lassi for 280. "
              "Delivery fee is 150, tax is 250, minimum order is 1000.")
MENU_PLAN = {"items": [
    {"name": "chicken tikka boti", "quantity": 2, "unit_price_pkr": 720, "substitutes": ["mutton seekh kabab"]},
    {"name": "naan", "quantity": 4, "unit_price_pkr": 60},
    {"name": "sweet lassi", "quantity": 1, "unit_price_pkr": 280, "optional": True},
]}


class _Hooks:
    def __init__(self, log):
        self._log = log

    async def inject(self, text):
        self._log.append(["inject", text])

    async def hangup(self):
        self._log.append(["hangup"])


async def _no_sleep(_secs):
    return None


async def _settle():
    for _ in range(8):
        await asyncio.sleep(0)


def _spec(spec) -> dict:
    return {"name": spec.name, "description": spec.description, "properties": spec.properties,
            "required": list(spec.required)}


def _strip_times(value):
    if isinstance(value, dict):
        return {k: _strip_times(v) for k, v in value.items() if k not in _TIME_KEYS}
    if isinstance(value, list):
        return [_strip_times(v) for v in value]
    return value


def _controller(brief, reports_dir: Path) -> CallController:
    return CallController(brief, reports_dir=reports_dir, now=FIXED_NOW, sleep=_no_sleep)


def _view(controller: CallController) -> dict:
    return {"instructions": controller.instructions, "tool_specs": [_spec(s) for s in controller.tool_specs()],
            "nudge_text": controller.nudge_text, "opening_text": controller.opening_text}


class _Call:
    """One scripted call; every observable step is appended to ``log``."""

    def __init__(self, brief, reports_dir: Path):
        self.log: list = []
        self.c = _controller(brief, reports_dir)
        self.c.attach_hooks(_Hooks(self.log))
        self.guard = SpokenTextGuard(
            on_goodbye=self.c.over_budget_goodbye_said, on_spoken=self.c.agent_spoke,
            on_mismatch_goodbye=self.c.mismatch_goodbye_said, on_order_goodbye=self.c.order_goodbye_said,
            rewrite=self.c.after_acknowledgement, on_no_prices_goodbye=self.c.no_prices_goodbye_said,
        )

    async def settle(self):
        await _settle()

    def restaurant(self, text):
        self.c.restaurant_spoke(text)
        self.log.append(["restaurant", text])

    async def say(self, *sentences):
        for s in sentences:
            self.log.append(["spoken", s, await self.guard(s, "sentence")])
        await self.settle()

    async def tool(self, name, args):
        ack = self.c.acknowledgement([name])
        out = await self.c.perform(name, args)
        self.log.append(["tool", name, args, ack, out.ok, out.message, bool(out.ended)])
        await self.settle()

    def turn(self, content="", interrupted=False):
        self.c.llm_turn_started()
        decision = self.c.llm_turn_ended(content, interrupted)
        self.log.append(["turn_ended", content, interrupted, decision.nudge, decision.text, decision.delay_secs])
        return decision

    def result(self) -> dict:
        report = self.c.report.model_dump(mode="json") if self.c.report else None
        return {"log": self.log, "finished": self.c.finished, "report": _strip_times(report),
                "transcript": [[t.role, t.text] for t in self.c.transcript]}


async def _fixed_call(tmp: Path) -> dict:
    call = _Call(load_brief(ROOT / "briefs" / "example.yaml"), tmp)
    call.c.channel_opened()
    await call.settle()  # nobody spoke: the opening line is injected
    call.turn("")  # an empty turn: nudged
    await call.settle()
    call.restaurant("Hello, how can I help? Chicken biryani is Rs 900 each, fish karahi Rs 500, delivery Rs 150, "
                    "no tax, no minimum order, total Rs 1950. Delivery takes 45 minutes.")
    call.turn("")  # the restaurant spoke since: no nudge
    await call.tool("add_item", {"name": "fish karahi", "quantity": 1, "unit_price_pkr": 500})  # never seafood
    await call.tool("add_item", {"name": "chicken biryani", "quantity": 2, "unit_price_pkr": 900})
    await call.tool("add_item", {"name": "chicken biryani", "quantity": 2, "unit_price_pkr": 900})  # same-turn repeat
    await call.tool("add_item", {"name": "chicken biryani"})  # missing quantity
    await call.tool("frobnicate", {})  # unknown tool
    await call.tool("set_fees", {"delivery_fee_pkr": 150, "tax_pkr": 0})
    await call.tool("set_minimum_order", {"minimum_pkr": 0})
    await call.tool("end_call", {"outcome": "ordered", "reason": "too early"})  # refused: not confirmed
    await call.say("Okay.", "Okay, two chicken biryani.", "Deliver to House 12, Street 4, F-7/2, Islamabad; "
                   "my number is 0300-0000000.")
    await call.say(*_GOODBYE)  # before confirming: ignored, so it can be said again later
    await call.tool("confirm_order", {"quoted_total_pkr": 1950, "delivery_minutes": 45})
    await call.say("Yes, please go ahead with the order.", "Thank you, goodbye.")  # ends the call as ordered
    await call.say("Yes, please go ahead with the order.", "Thank you, goodbye.")  # repeats are dropped
    await call.tool("end_call", {"outcome": "ordered", "reason": "done"})
    return call.result()


async def _menu_call(tmp: Path) -> dict:
    restaurant = load_restaurant(ROOT / "restaurants" / "bundu_khan.yaml")
    call = _Call(brief_from_restaurant(restaurant, restaurant.goal, FIXED_NOW), tmp)
    before = _view(call.c)
    call.turn("")
    call.restaurant("Assalam o alaikum, Bundu Khan.")
    call.turn("")
    await call.tool("plan_order", MENU_PLAN)  # refused: the restaurant has not offered anything yet
    await call.tool("add_item", {"name": "naan", "quantity": 1, "unit_price_pkr": 60})  # refused: make a plan first
    await call.say("What do you have in BBQ, and the prices?")
    call.restaurant(MENU_HEARD)
    await call.tool("plan_order", MENU_PLAN)  # refused: fees, tax and minimum first
    await call.tool("set_fees", {"delivery_fee_pkr": 150, "tax_pkr": 250})
    await call.tool("set_minimum_order", {"minimum_pkr": 1000})
    await call.tool("plan_order", MENU_PLAN)  # accepted
    after = _view(call.c)
    call.turn("")
    await call.tool("add_item", {"name": "chicken tikka boti", "quantity": 2})
    await call.tool("add_item", {"name": "naan", "quantity": 4})
    call.restaurant("Your total is 2080 rupees, delivery in 45 minutes. Shall I place the order?")
    await call.say("Deliver to House 12, Street 4, F-7/2, Islamabad; my number is 0300-0000000.")
    await call.tool("confirm_order", {"quoted_total_pkr": 2080, "delivery_minutes": 45})
    await call.tool("end_call", {"outcome": "ordered", "reason": "done"})
    await call.say(*_GOODBYE)
    result = call.result()
    result.update(before_plan=before, after_plan=after)
    return result


async def _dropped_call(tmp: Path) -> dict:
    call = _Call(load_brief(ROOT / "briefs" / "example.yaml"), tmp)
    call.restaurant("Biryani is Rs 900 each, delivery Rs 150, no tax, no minimum order, total Rs 1950. "
                    "Delivery takes 45 minutes.")
    await call.tool("add_item", {"name": "chicken biryani", "quantity": 2, "unit_price_pkr": 900})
    await call.tool("set_fees", {"delivery_fee_pkr": 150, "tax_pkr": 0})
    await call.tool("set_minimum_order", {"minimum_pkr": 0})
    await call.say("Deliver to House 12, Street 4, F-7/2, Islamabad; my number is 0300-0000000.")
    await call.tool("confirm_order", {"quoted_total_pkr": 1950, "delivery_minutes": 45})
    await call.c.drop()
    await call.c.drop()  # a second drop changes nothing
    return call.result()


async def build_snapshot() -> dict:
    briefs, restaurants = {}, {}
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for folder in ("briefs", "evals/briefs"):
            for path in sorted((ROOT / folder).glob("*.yaml")):
                brief = load_brief(path)
                entry = _view(_controller(brief, tmp))
                entry["stt_hint"] = stt_hint(brief)
                briefs[f"{folder}/{path.name}"] = entry
        for path in sorted((ROOT / "restaurants").glob("*.yaml")):
            restaurant = load_restaurant(path)
            brief = brief_from_restaurant(restaurant, restaurant.goal, FIXED_NOW)
            assert brief.menu_mode
            restaurants[f"restaurants/{path.name}"] = {
                **_view(_controller(brief, tmp)), "stt_hint": stt_hint(brief, restaurant.item_names())}
        calls = {"fixed_list": await _fixed_call(tmp / "a"), "menu": await _menu_call(tmp / "b"),
                 "dropped": await _dropped_call(tmp / "c")}
    return {
        "briefs": briefs,
        "restaurants": restaurants,
        "calls": calls,
        "tool_specs": [_spec(s) for s in TOOL_SPECS],
        "plan_order_spec": _spec(PLAN_ORDER_SPEC),
        "opening_text": OPENING_TEXT,
        "nudge_text": NUDGE_TEXT,
        "menu_nudge_text": MENU_NUDGE_TEXT,
        "goodbyes": {
            "over_budget": OVER_BUDGET_GOODBYE,
            "no_prices": NO_PRICES_GOODBYE,
            "mismatch": MISMATCH_GOODBYE,
            "order": ORDER_GOODBYE,
        },
    }


def _canonical(data: dict) -> dict:
    return json.loads(json.dumps(data, default=str))  # tuples to lists, as the file stores them


async def test_restaurant_texts_byte_identical_to_snapshot():
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    actual = _canonical(await build_snapshot())
    assert actual.keys() == expected.keys()
    for key in expected:
        assert actual[key] == expected[key], key


if __name__ == "__main__":
    if "--write" not in sys.argv:
        raise SystemExit("pass --write to regenerate the snapshot")
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    data = asyncio.run(build_snapshot())
    SNAPSHOT.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
