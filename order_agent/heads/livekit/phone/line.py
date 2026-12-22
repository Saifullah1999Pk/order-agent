"""The help line's number on LiveKit (spec 012 T019, FR-007): a trunk that lets in only callers with the password, and a
rule that gives each of them a room with our agent in it.

Both carry the agent's dispatch name (ORDER_AGENT_LIVEKIT_NAME), so a test line and the live line never touch each other
(FR-014). They are made by an explicit command (__main__.py), not at every start: a new trunk needs a few seconds to work.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from livekit import api

from order_agent.config import Settings
from order_agent.heads.livekit.phone.rooms import incoming_room_prefix

PHONE_IN = "phone_in"  # the dispatch metadata's key for the job that takes incoming calls
MIN_PASSWORD = 12  # an open line would let strangers use up the free phone minutes
RING_SECS = 40  # an agent that has just finished a call loads its speech models again; after this: a busy signal
MAX_CALL_SECS = 31 * 60  # LiveKit hangs up then, even if every process of ours is gone
_WORD = re.compile(r"[A-Za-z0-9._+-]{1,60}")


@dataclass(frozen=True)
class HelpLine:
    """What a record shows for our own end of an incoming call, as a saved phone's id and name."""

    id: str = "line"
    name: str = "Help line"


class LineError(ValueError):
    """The line cannot be set up with these settings; the message never holds the password."""


def _line_name(settings: Settings) -> str:
    return f"{settings.livekit_name} phone-in"


def _check(settings: Settings) -> None:
    for setting, value in (("NAME", settings.line_name), ("USER", settings.line_user)):
        if not _WORD.fullmatch(value or ""):
            raise LineError(f"ORDER_AGENT_LINE_{setting} must be 1 to 60 letters, digits or . _ + -")
    if len((settings.line_password or "").strip()) < MIN_PASSWORD:
        raise LineError(f"ORDER_AGENT_LINE_PASSWORD must have at least {MIN_PASSWORD} characters: without it strangers "
                        "could use the line")


def _trunk(settings: Settings) -> api.SIPInboundTrunkInfo:
    trunk = api.SIPInboundTrunkInfo(name=_line_name(settings), numbers=[settings.line_name],
                                    auth_username=settings.line_user, auth_password=settings.line_password)
    trunk.ringing_timeout.seconds = RING_SECS
    trunk.max_call_duration.seconds = MAX_CALL_SECS
    return trunk


def _rule(settings: Settings, trunk_id: str, job_id: str, choice_id: str) -> api.SIPDispatchRuleInfo:
    """One room per caller, named after the line: the rule named "individual" would put the last four digits of the
    caller's number in the room's name, hidden or not (livekit/protocol sip.go)."""
    return api.SIPDispatchRuleInfo(
        name=_line_name(settings), trunk_ids=[trunk_id], hide_phone_number=True,
        rule=api.SIPDispatchRule(dispatch_rule_callee=api.SIPDispatchRuleCallee(
            room_prefix=incoming_room_prefix(settings), randomize=True)),
        room_config=api.RoomConfiguration(agents=[api.RoomAgentDispatch(
            agent_name=settings.livekit_name, metadata=json.dumps({PHONE_IN: job_id, "choice_id": choice_id}))]),
    )


async def _ours(lk: Any, settings: Settings) -> tuple[list, list, list]:
    """Our trunks, our rules, and everybody else's trunks."""
    trunks = (await lk.sip.list_inbound_trunk(api.ListSIPInboundTrunkRequest())).items
    rules = (await lk.sip.list_dispatch_rule(api.ListSIPDispatchRuleRequest())).items
    name = _line_name(settings)
    return ([t for t in trunks if t.name == name], [r for r in rules if r.name == name],
            [t for t in trunks if t.name != name])


async def _remove(lk: Any, trunks: list, rules: list) -> None:
    for rule in rules:
        await lk.sip.delete_dispatch_rule(api.DeleteSIPDispatchRuleRequest(sip_dispatch_rule_id=rule.sip_dispatch_rule_id))
    for trunk in trunks:
        await lk.sip.delete_trunk(api.DeleteSIPTrunkRequest(sip_trunk_id=trunk.sip_trunk_id))


async def setup_line(lk: Any, settings: Settings, job_id: str, choice_id: str) -> None:
    """Makes the line, or changes the one we have to these settings; any further ones with our name go, since they would
    take calls with an old password. LineError: the settings will not do."""
    _check(settings)
    trunks, rules, others = await _ours(lk, settings)
    if any(settings.line_name in t.numbers for t in others):
        raise LineError("another line already uses this ORDER_AGENT_LINE_NAME; choose a different one")
    await _remove(lk, trunks[1:], rules[1:])
    if trunks:
        trunk_id = trunks[0].sip_trunk_id
        await lk.sip.update_inbound_trunk(trunk_id, _trunk(settings))
    else:
        made = await lk.sip.create_inbound_trunk(api.CreateSIPInboundTrunkRequest(trunk=_trunk(settings)))
        trunk_id = made.sip_trunk_id
    rule = _rule(settings, trunk_id, job_id, choice_id)
    if rules:
        await lk.sip.update_dispatch_rule(rules[0].sip_dispatch_rule_id, rule)
    else:
        await lk.sip.create_dispatch_rule(api.CreateSIPDispatchRuleRequest(dispatch_rule=rule))


async def remove_line(lk: Any, settings: Settings) -> int:
    """Removes our line, and nothing else; how many things were removed."""
    trunks, rules, _ = await _ours(lk, settings)
    await _remove(lk, trunks, rules)
    return len(trunks) + len(rules)
