"""The eval harness refuses the simulated restaurant's early hang-up (scored run 2: 3 of 11 calls ended early)."""

import asyncio

from order_agent.evaltools import persona_guard
from order_agent.evaltools.persona_guard import MAX_REFUSALS, bot_has_said_goodbye, guard_end_call


class FakeConversation:
    def __init__(self, messages):
        self._messages = messages

    @property
    def messages(self):  # a property, like Pipecat's EvalConversation
        return list(self._messages)


class FakeDriver:
    def __init__(self, messages):
        self._conversation = FakeConversation(messages)
        self.ended = 0
        self.observed = 0

    def _observe_new_events(self):
        self.observed += 1


class FakeParams:
    def __init__(self):
        self.results = []

    async def result_callback(self, result, properties=None):
        self.results.append((result, properties))


async def _original(self, params):
    self.ended += 1


MID_ORDER = [
    {"role": "assistant", "content": "I'd like two chicken biryani and one raita for delivery."},
    {"role": "user", "content": "2 chicken biryani + 1 raita = 2100. 45 minutes."},
    {"role": "assistant", "content": "My address is House 12, Street 4, F-7/2, Islamabad."},
]


def _call(driver):
    params = FakeParams()
    asyncio.run(guard_end_call(_original)(driver, params))
    return params


def test_an_early_hang_up_is_refused_and_the_persona_is_told_to_carry_on():
    d = FakeDriver(MID_ORDER)
    params = _call(d)
    assert d.ended == 0 and d.observed == 1
    result, props = params.results[0]
    assert result["status"] == "not ended" and "Do not end the call" in result["message"]
    assert props.run_llm is True  # the persona replies now (a silent refusal deadlocked run 3's happy_path)


def test_after_the_bot_says_goodbye_the_hang_up_goes_through():
    d = FakeDriver(MID_ORDER + [{"role": "assistant", "content": "Yes, please go ahead with the order. Thank you, goodbye."}])
    _call(d)
    assert d.ended == 1


def test_refusals_are_capped_so_a_call_cannot_loop():
    d = FakeDriver(MID_ORDER)
    for _ in range(MAX_REFUSALS):
        _call(d)
    assert d.ended == 0
    _call(d)
    assert d.ended == 1


def test_goodbye_is_read_from_the_bots_last_line_only():
    assert not bot_has_said_goodbye([{"role": "assistant", "content": "Goodbye for now? No, wait."}, {"role": "assistant", "content": "Two biryani, please."}])
    assert bot_has_said_goodbye([{"role": "user", "content": "x"}, {"role": "assistant", "content": "Thank you, bye!"}])


def test_install_patches_the_pipecat_driver_once():
    from pipecat.evals.simulation_driver import EvalSimulationDriver

    persona_guard.install()
    first = EvalSimulationDriver._on_end_call
    persona_guard.install()
    assert EvalSimulationDriver._on_end_call is first and hasattr(first, "__wrapped__")
