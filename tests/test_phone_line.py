"""The help line's trunk and rule on LiveKit (spec 012 T019, FR-007, FR-014): made, updated, removed. Fake API only."""

import json
from types import SimpleNamespace

import pytest
from livekit import api

from livekit_web_fakes import TEST_KEY, TEST_SECRET, TEST_URL
from order_agent.config import Settings
from order_agent.heads.livekit.phone import __main__ as command
from order_agent.heads.livekit.phone.line import LineError, remove_line, setup_line

PASSWORD = "correct-horse-battery"


class FakeSip:
    """LiveKit's SIP service, holding what was made."""

    def __init__(self) -> None:
        self.trunks: dict[str, api.SIPInboundTrunkInfo] = {}
        self.rules: dict[str, api.SIPDispatchRuleInfo] = {}
        self.log: list[str] = []
        self.count = 0
        self.fail: dict[str, Exception] = {}

    def _did(self, what: str) -> None:
        self.log.append(what)
        if what in self.fail:
            raise self.fail[what]

    def _id(self, kind: str) -> str:
        self.count += 1
        return f"{kind}_{self.count}"

    async def list_inbound_trunk(self, _req):
        return SimpleNamespace(items=list(self.trunks.values()))

    async def list_dispatch_rule(self, _req):
        return SimpleNamespace(items=list(self.rules.values()))

    async def create_inbound_trunk(self, req):
        self._did("create trunk")
        made = api.SIPInboundTrunkInfo()
        made.CopyFrom(req.trunk)
        made.sip_trunk_id = self._id("ST")
        self.trunks[made.sip_trunk_id] = made
        return made

    async def update_inbound_trunk(self, trunk_id, trunk):
        self._did("update trunk")
        made = api.SIPInboundTrunkInfo()
        made.CopyFrom(trunk)
        made.sip_trunk_id = trunk_id
        self.trunks[trunk_id] = made
        return made

    async def create_dispatch_rule(self, req):
        self._did("create rule")
        made = api.SIPDispatchRuleInfo()
        made.CopyFrom(req.dispatch_rule)
        made.sip_dispatch_rule_id = self._id("SDR")
        self.rules[made.sip_dispatch_rule_id] = made
        return made

    async def update_dispatch_rule(self, rule_id, rule):
        self._did("update rule")
        made = api.SIPDispatchRuleInfo()
        made.CopyFrom(rule)
        made.sip_dispatch_rule_id = rule_id
        self.rules[rule_id] = made
        return made

    async def delete_dispatch_rule(self, req):
        self._did("delete rule")
        del self.rules[req.sip_dispatch_rule_id]

    async def delete_trunk(self, req):
        self._did("delete trunk")
        del self.trunks[req.sip_trunk_id]


@pytest.fixture
def lk():
    return SimpleNamespace(sip=FakeSip())


def _settings(**values) -> Settings:
    return Settings(**{**dict(livekit_url=TEST_URL, livekit_api_key=TEST_KEY, livekit_api_secret=TEST_SECRET,
                              livekit_name="order-agent-test", line_name="helpline-test", line_user="caller",
                              line_password=PASSWORD), **values})


async def test_the_trunk_wants_the_password_and_the_rule_sends_calls_to_our_agent_only(lk):
    await setup_line(lk, _settings(), "help_line", "bundu_khan")
    (trunk,), (rule,) = lk.sip.trunks.values(), lk.sip.rules.values()
    assert (list(trunk.numbers), trunk.auth_username, trunk.auth_password) == (["helpline-test"], "caller", PASSWORD)
    assert "order-agent-test" in trunk.name and rule.name == trunk.name
    assert 0 < trunk.ringing_timeout.seconds <= 60 and 0 < trunk.max_call_duration.seconds <= 3600
    assert list(rule.trunk_ids) == [trunk.sip_trunk_id] and rule.hide_phone_number
    (agent,) = rule.room_config.agents
    assert agent.agent_name == "order-agent-test"
    assert json.loads(agent.metadata) == {"phone_in": "help_line", "choice_id": "bundu_khan"}


async def test_every_caller_gets_a_room_of_their_own_whose_name_says_nothing_about_them(lk):
    """LiveKit's individual rule puts the last four digits of even a hidden number in the room's name."""
    await setup_line(lk, _settings(), "help_line", "bundu_khan")
    (rule,) = lk.sip.rules.values()
    assert rule.rule.WhichOneof("rule") == "dispatch_rule_callee"
    callee = rule.rule.dispatch_rule_callee
    assert callee.randomize and callee.room_prefix.startswith("order-agent-test")


async def test_a_second_setup_updates_the_same_line(lk):
    await setup_line(lk, _settings(), "help_line", "bundu_khan")
    await setup_line(lk, _settings(line_name="helpline-two", line_password="another-long-password"), "help_line", "crumble")
    (trunk,), (rule,) = lk.sip.trunks.values(), lk.sip.rules.values()
    assert list(trunk.numbers) == ["helpline-two"] and trunk.auth_password == "another-long-password"
    assert json.loads(rule.room_config.agents[0].metadata)["choice_id"] == "crumble"
    assert lk.sip.log == ["create trunk", "create rule", "update trunk", "update rule"]


async def test_a_setup_that_broke_off_is_completed_by_the_next(lk):
    lk.sip.fail["create rule"] = api.ServerError("internal", "x", status=500)
    with pytest.raises(api.ServerError):
        await setup_line(lk, _settings(), "help_line", "bundu_khan")
    lk.sip.fail.clear()
    await setup_line(lk, _settings(), "help_line", "bundu_khan")
    assert len(lk.sip.trunks) == len(lk.sip.rules) == 1


async def test_the_test_line_and_the_live_line_do_not_touch_each_other(lk):
    live = _settings(livekit_name="order-agent", line_name="helpline")
    await setup_line(lk, live, "help_line", "bundu_khan")
    await setup_line(lk, _settings(), "help_line", "bundu_khan")
    assert len(lk.sip.trunks) == len(lk.sip.rules) == 2
    assert await remove_line(lk, _settings()) == 2
    (trunk,), (rule,) = lk.sip.trunks.values(), lk.sip.rules.values()
    assert list(trunk.numbers) == ["helpline"] and rule.room_config.agents[0].agent_name == "order-agent"
    assert await remove_line(lk, _settings()) == 0


async def test_a_line_name_another_line_uses_is_refused(lk):
    await setup_line(lk, _settings(livekit_name="order-agent"), "help_line", "bundu_khan")
    with pytest.raises(LineError, match="ORDER_AGENT_LINE_NAME"):
        await setup_line(lk, _settings(), "help_line", "bundu_khan")
    assert len(lk.sip.trunks) == 1


@pytest.mark.parametrize("values, setting", [
    ({"line_password": None}, "PASSWORD"), ({"line_password": "elevenchars"}, "PASSWORD"),
    ({"line_password": " " * 12}, "PASSWORD"), ({"line_user": None}, "USER"), ({"line_name": None}, "NAME"),
    ({"line_name": "help line"}, "NAME"), ({"line_user": 'a"b'}, "USER")])
async def test_no_line_without_a_name_a_user_and_a_long_password(lk, values, setting):
    with pytest.raises(LineError, match=f"ORDER_AGENT_LINE_{setting}"):
        await setup_line(lk, _settings(**values), "help_line", "bundu_khan")
    assert lk.sip.log == []


# --- the command


def _run(lk, *argv, **values):
    closed = []

    async def aclose():
        closed.append(True)

    lk.aclose = aclose
    code = command.main(list(argv), settings=_settings(**values), api_factory=lambda _settings: lk)
    assert closed or code
    return code


def test_the_command_sets_up_and_removes_and_never_shows_the_password(lk, capsys):
    assert _run(lk, "setup-line") == 0
    assert len(lk.sip.trunks) == 1
    assert _run(lk, "remove-line") == 0
    assert not lk.sip.trunks and not lk.sip.rules
    out = capsys.readouterr()
    assert "order-agent-test" in out.out and PASSWORD not in out.out + out.err


def test_the_command_says_what_is_wrong_in_one_line(lk, capsys):
    assert _run(lk, "setup-line", line_password="short") == 1
    assert "12" in capsys.readouterr().err
    lk.sip.fail["create trunk"] = api.ServerError("invalid_argument", f"bad {PASSWORD}", status=400)
    assert _run(lk, "setup-line") == 1
    err = capsys.readouterr().err
    assert "invalid_argument" in err and PASSWORD not in err
    assert _run(lk, "setup-line", livekit_url=None) == 1


async def test_extra_lines_with_our_exact_name_are_removed(lk):
    """Review M4: left by two set-ups at once, they would go on taking calls with the old password."""
    await setup_line(lk, _settings(), "help_line", "bundu_khan")
    (trunk,), (rule,) = list(lk.sip.trunks.values()), list(lk.sip.rules.values())
    for number in ("a", "b"):
        extra = api.SIPInboundTrunkInfo(sip_trunk_id=f"ST_{number}", name=trunk.name, numbers=[f"old-{number}"])
        lk.sip.trunks[extra.sip_trunk_id] = extra
        lk.sip.rules[f"SDR_{number}"] = api.SIPDispatchRuleInfo(sip_dispatch_rule_id=f"SDR_{number}", name=rule.name)
    other = api.SIPInboundTrunkInfo(sip_trunk_id="ST_other", name=trunk.name + " 2", numbers=["other"])
    lk.sip.trunks["ST_other"] = other
    await setup_line(lk, _settings(), "help_line", "bundu_khan")
    assert set(lk.sip.trunks) == {trunk.sip_trunk_id, "ST_other"} and set(lk.sip.rules) == {rule.sip_dispatch_rule_id}


@pytest.mark.parametrize("argv", [("--choice", "nope"), ("--job", "nope"), ("--job", "restaurant_order")])
def test_the_command_checks_the_job_and_the_restaurant_first(lk, capsys, argv):
    """Review M3: a wrong one would be noticed only when a customer calls."""
    assert _run(lk, "setup-line", *argv) == 1
    assert lk.sip.log == [] and capsys.readouterr().err.strip()
