"""The tool executor with FakeHA and fake stores.

The main test is ``test_out_of_scope_call_never_reaches_ha_or_a_store``. It
runs a table of out-of-scope calls for every registered tool, and fails if a
tool has no case. For each call it proves three things: the executor denies
the call, FakeHA receives no command, and no fake store receives a call.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.tools.notes import NOTE_TOOLS
from hagent_app.tools.radio_tools import RADIO_TOOLS
from helpers.fake_ha import FakeHA
from helpers.home import DEV_BEDROOM, DEV_THERMO
from helpers.tools import ALL_TOOLS, Harness, harness
from helpers.wait import wait_until


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        yield value


@dataclass(frozen=True)
class Case:
    """One out-of-scope call."""

    tool: str
    args: dict[str, Any]
    code: str
    definition: dict[str, Any] = field(default_factory=dict)
    # "other_owner": the item belongs to another agent.
    setup: str = ""


READ_HALL = {"tools__ha": {"level": "read", "scope": {"entities": ["light.hall"]}}}
CONTROL_KITCHEN = {"tools__ha": {"level": "control", "scope": {"areas": ["kitchen"]}}}
READ_WEATHER = {"tools__ha": {"level": "read", "scope": {"entities": ["weather.home"]}}}


def _ro(domain: str, fields: list[str]) -> dict[str, Any]:
    """A response-only service description with a declared entity target."""
    return {
        "fields": {f: {"selector": {}} for f in fields},
        "target": {"entity": [{"domain": [domain]}]},
        "response": {"optional": False},
    }


# Response-only services that are not on the read allowlist (task-47).
# assist_satellite and ai_task have a declared target here, as a future HA
# could add one.
EXTRA_SERVICES: dict[str, dict[str, Any]] = {
    "media_player": {
        "browse_media": _ro("media_player", ["media_content_id"]),
        "search_media": _ro("media_player", ["search_query"]),
    },
    "assist_satellite": {"ask_question": _ro("assist_satellite", ["question"])},
    "ai_task": {"generate_image": _ro("ai_task", ["task_name", "instructions"])},
    "custom_x": {"get_data": _ro("custom_x", ["key"])},
    "calendar": {"get_events": _ro("calendar", ["duration"])},
    "light": {"get_info": _ro("light", ["key"])},
}
# light.get_info is response-only, and the services list permits it.
READ_LOUNGE_LIGHT = {
    "tools__ha": {
        "level": "read",
        "scope": {"entities": ["light.lounge"]},
        "services": ["light.get_info"],
    }
}
READ_ALL = {"tools__ha": {"level": "read", "scope": {"all": True}}}


def _ro_call(entity_id: str, service: str, **data: Any) -> dict[str, Any]:
    return {
        "domain": entity_id.split(".", 1)[0],
        "service": service,
        "target": {"entity_id": entity_id},
        "data": data,
        "return_response": True,
    }


FORECAST: dict[str, Any] = {
    "domain": "weather",
    "service": "get_forecasts",
    "target": {"entity_id": "weather.home"},
    "data": {"type": "hourly"},
    "return_response": True,
}

# Regressions for review-8 (security review of task-8). Each one was a
# working bypass before the fix.
REVIEW_8_CASES = [
    # Finding 1: a cross-domain service with unscoped selectors in its data.
    Case(
        "ha.call_service",
        {
            "domain": "recorder",
            "service": "purge_entities",
            "target": {"entity_id": "input_boolean.guest"},
            "data": {"entity_globs": ["*"], "keep_days": 0},
        },
        "indirect_service",
        {"outputs": ["input_boolean.guest"]},
    ),
    Case(
        "ha.call_service",
        {
            "domain": "recorder",
            "service": "purge_entities",
            "target": {"entity_id": "light.hall"},
            "data": {"entity_globs": ["*"], "domains": ["lock", "sensor"]},
        },
        # The scope names the service, but it declares no entity target.
        "target_not_declared",
        {
            "tools__ha": {
                "level": "control",
                "scope": {"entities": ["light.hall"]},
                "services": ["recorder.purge_entities"],
            }
        },
    ),
    Case(
        "ha.call_service",
        {
            "domain": "zwave_js",
            "service": "multicast_set_value",
            "target": {"entity_id": "light.hall"},
            "data": {
                "broadcast": True,
                "command_class": 37,
                "property": "targetValue",
                "value": True,
            },
        },
        "indirect_service",
        {"outputs": ["light.hall"]},
    ),
    Case(
        "ha.call_service",
        {
            "domain": "remote_bridge",
            "service": "send",
            "target": {"entity_id": "light.hall"},
            "data": {"command": "x"},
        },
        "cross_domain",
        {"outputs": ["light.hall"]},
    ),
    Case(
        "ha.call_service",
        {
            "domain": "light",
            "service": "turn_on",
            "target": {"entity_id": "light.kitchen"},
            "data": {"entity_globs": ["*"]},
        },
        "unknown_field",
        CONTROL_KITCHEN,
    ),
    # Finding 2: group.set and group.remove on a group outside the scope.
    Case(
        "ha.call_service",
        {
            "domain": "group",
            "service": "set",
            "data": {"object_id": "everyone", "entities": ["light.hall"]},
        },
        "out_of_scope",
        {
            "tools__ha": {
                "level": "control",
                "scope": {"entities": ["light.hall"]},
                "services": ["group.set", "group.remove"],
            }
        },
    ),
    Case(
        "ha.call_service",
        {"domain": "group", "service": "remove", "data": {"object_id": "everyone"}},
        "out_of_scope",
        {
            "tools__ha": {
                "level": "control",
                "scope": {"entities": ["light.hall"]},
                "services": ["group.set", "group.remove"],
            }
        },
    ),
    # Finding 3: an empty or stale state cache.
    Case(
        "ha.call_service",
        {
            "domain": "light",
            "service": "turn_on",
            "target": {"entity_id": "light.hall"},
        },
        "states_unavailable",
        {"tools__ha": {"level": "control", "scope": {"entities": ["light.hall"]}}},
        setup="stale_states",
    ),
    Case(
        "ha.get_state",
        {"entity_id": "light.hall"},
        "states_unavailable",
        READ_HALL,
        setup="stale_states",
    ),
    Case(
        "ha.find_entities",
        {},
        "states_unavailable",
        READ_HALL,
        setup="stale_states",
    ),
]


START = "2026-11-01T00:00:00Z"

# Task-35: the output file of the data tools. A code agent has no analysis
# workspace (TASK-255.3 removed the pipeline harness, the last harness with
# one), so the data tools refuse each output file.
WORKSPACE_CASES = [
    Case(
        "ha.get_history",
        {"entity_ids": ["light.hall"], "start": START, "output_file": "h.csv"},
        "output_file_retired",
        READ_HALL,
    ),
]

# Peer messages (task-55): both cores must allow the pair. test_peers.py
# has the depth, rate and receiver cases.
PEER = {"tools__peer": True}
PEER_CASES = [
    Case("peer.list", {}, "tool_off"),
    Case("peer.list", {"agent_id": "x"}, "invalid_arguments", PEER),
    Case("peer.send", {"to": "x", "text": "hi"}, "tool_off"),
    Case("peer.send", {"to": "Other", "text": "hi"}, "peer_not_allowed", PEER),
    Case("peer.send", {"to": "Other", "text": ""}, "invalid_arguments", PEER),
    Case(
        "peer.send",
        {"to": "Other", "text": "hi"},
        "peer_not_allowed",
        PEER,
        "peer_unlisted",
    ),
    Case(
        "peer.send",
        {"to": "Other", "text": "hi"},
        "peer_not_accepted",
        PEER,
        "peer_one_way",
    ),
]


ROOM_OUTPUT = {"key": "room", "name": "Room", "platform": "sensor"}
SELF_ONLY = {"tools__self": True}
NOTE = {"target": "light.hall", "text": "Behind the door", "seen": "0" * 12}

CASES = [
    # output.set (task-64): only the outputs of the invocation agent
    Case("output.set", {"values": {"room": "Hall"}}, "tool_off"),
    Case(
        "output.set",
        {"values": {"room": "Hall"}},
        "unknown_output",
        SELF_ONLY,
        "other_output",
    ),
    Case(
        "output.set",
        {"values": {"room": "Hall"}, "agent_id": "<other agent>"},
        "invalid_arguments",
        SELF_ONLY,
        "other_output",
    ),
    Case(
        "output.set",
        {"values": {"room": "Hall", "zone": "home"}},
        "unknown_output",
        SELF_ONLY,
        "own_output",
    ),
    Case(
        "output.set", {"values": {"room": 3}}, "invalid_value", SELF_ONLY, "own_output"
    ),
    # ha
    Case("ha.get_state", {"entity_id": "light.kitchen"}, "out_of_scope", READ_HALL),
    Case("ha.get_state", {"entity_id": "light.hall"}, "tool_off"),
    # Task-53: a list with one ID outside the scope refuses the whole call.
    Case(
        "ha.get_state",
        {"entity_id": ["light.hall", "light.kitchen"]},
        "out_of_scope",
        READ_HALL,
    ),
    Case("ha.get_state", {"entity_id": ["light.hall"]}, "tool_off"),
    Case(
        "ha.get_state",
        {"entity_id": [f"light.l{n}" for n in range(51)]},
        "invalid_arguments",
        READ_HALL,
    ),
    Case("ha.get_state", {"entity_id": []}, "invalid_arguments", READ_HALL),
    Case(
        "ha.get_state",
        {"entity_id": ["light.hall", "Light.Bad"]},
        "invalid_arguments",
        READ_HALL,
    ),
    Case("ha.find_entities", {"query": "hall"}, "tool_off"),
    Case("ha.find_entities", {"domain": "Light"}, "invalid_arguments", READ_HALL),
    Case(
        "ha.get_history",
        {"entity_ids": ["light.hall", "lock.front"], "start": "2026-11-01T00:00:00Z"},
        "out_of_scope",
        READ_HALL,
    ),
    Case(
        "ha.get_statistics",
        {"statistic_ids": ["light.kitchen"], "start": "2026-11-01T00:00:00Z"},
        "out_of_scope",
        READ_HALL,
    ),
    Case(
        "ha.get_statistics",
        {"statistic_ids": ["sensor:external"], "start": "2026-11-01T00:00:00Z"},
        "invalid_arguments",
        READ_HALL,
    ),
    Case(
        "ha.call_service",
        {
            "domain": "light",
            "service": "turn_on",
            "target": {"entity_id": "light.hall"},
        },
        "out_of_scope",
        CONTROL_KITCHEN,
    ),
    Case(
        "ha.call_service",
        {"domain": "light", "service": "turn_on", "target": {"area_id": "lounge"}},
        "out_of_scope",
        CONTROL_KITCHEN,
    ),
    Case(
        "ha.call_service",
        {"domain": "light", "service": "turn_off", "target": {"floor_id": "ground"}},
        "out_of_scope",
        CONTROL_KITCHEN,
    ),
    Case(
        "ha.call_service",
        {
            "domain": "light",
            "service": "turn_on",
            "target": {"entity_id": "light.kitchen"},
            "data": {"flash": "lock.front"},
        },
        "out_of_scope",
        CONTROL_KITCHEN,
    ),
    Case(
        "ha.call_service",
        {"domain": "light", "service": "turn_on", "target": {"area_id": "kitchen"}},
        "out_of_scope",
        CONTROL_KITCHEN,
        setup="group",
    ),
    Case(
        "ha.call_service",
        {"domain": "script", "service": "morning"},
        "indirect_service",
        {"tools__ha": {"level": "control", "scope": {"all": True}}},
    ),
    Case(
        "ha.call_service",
        {"domain": "conversation", "service": "process", "data": {"text": "t"}},
        "no_target",
        {"tools__ha": {"level": "control", "scope": {"all": True}}},
    ),
    # The read level permits only response-only services (task-47).
    Case(
        "ha.call_service",
        {
            "domain": "light",
            "service": "turn_on",
            "target": {"entity_id": "light.hall"},
            "return_response": True,
        },
        "not_response_only",
        READ_HALL,
    ),
    Case("ha.call_service", FORECAST, "out_of_scope", READ_HALL),
    Case(
        "ha.call_service",
        {**FORECAST, "return_response": False},
        "return_response_required",
        READ_WEATHER,
    ),
    Case(
        "ha.call_service",
        {**FORECAST, "data": {"type": "lock.front"}},
        "out_of_scope",
        READ_WEATHER,
    ),
    Case("ha.call_service", FORECAST, "tool_off"),
    # Response-only, but not on the allowlist: refused at read level.
    Case(
        "ha.call_service",
        _ro_call("media_player.lounge", "browse_media", media_content_id="x"),
        "not_allowlisted",
        READ_ALL,
        setup="extra_services",
    ),
    Case(
        "ha.call_service",
        _ro_call("media_player.lounge", "search_media", search_query="x"),
        "not_allowlisted",
        READ_ALL,
        setup="extra_services",
    ),
    Case(
        "ha.call_service",
        _ro_call("assist_satellite.hall", "ask_question", question="q"),
        "not_allowlisted",
        READ_ALL,
        setup="extra_services",
    ),
    Case(
        "ha.call_service",
        _ro_call("ai_task.main", "generate_image", task_name="t"),
        "not_allowlisted",
        READ_ALL,
        setup="extra_services",
    ),
    Case(
        "ha.call_service",
        _ro_call("custom_x.box", "get_data", key="k"),
        "not_allowlisted",
        READ_ALL,
        setup="extra_services",
    ),
    # An area or floor target that resolves to entities inside and outside
    # the read scope (lounge: light.lounge and light.kitchen_spot).
    Case(
        "ha.call_service",
        {
            "domain": "light",
            "service": "get_info",
            "target": {"area_id": "lounge"},
            "return_response": True,
        },
        "out_of_scope",
        READ_LOUNGE_LIGHT,
        setup="extra_services",
    ),
    Case(
        "ha.call_service",
        {
            "domain": "light",
            "service": "get_info",
            "target": {"floor_id": "ground"},
            "return_response": True,
        },
        "out_of_scope",
        READ_LOUNGE_LIGHT,
        setup="extra_services",
    ),
    # At control, a call that is not response-only on an entity in the read
    # scope but outside the control scope keeps out_of_scope.
    Case(
        "ha.call_service",
        {
            "domain": "light",
            "service": "turn_on",
            "target": {"entity_id": "light.hall"},
            "return_response": True,
        },
        "out_of_scope",
        {**CONTROL_KITCHEN, "inputs__entities": ["light.hall"]},
    ),
    # The services list adds a service, but not entities outside the scope.
    Case(
        "ha.call_service",
        _ro_call("custom_x.other", "get_data", key="k"),
        "out_of_scope",
        {
            "tools__ha": {
                "level": "read",
                "scope": {"entities": ["custom_x.box"]},
                "services": ["custom_x.get_data"],
            }
        },
        setup="extra_services",
    ),
    Case(
        "ha.admin_read",
        {"command": {"type": "config/entity_registry/list"}},
        "tool_off",
        CONTROL_KITCHEN,
    ),
    Case(
        "ha.admin_read",
        {"command": {"type": "auth/current_user"}},
        "command_not_permitted",
        {"tools__ha": {"level": "admin"}},
    ),
    Case(
        "ha.admin_change",
        {"command": {"type": "input_boolean/delete", "input_boolean_id": "guest"}},
        "tool_off",
        CONTROL_KITCHEN,
    ),
    Case(
        "ha.admin_change",
        {"command": {"type": "execute_script", "sequence": []}},
        "command_not_permitted",
        {"tools__ha": {"level": "admin"}},
    ),
    # TASK-254.3: the radio tools have the group as their whole scope.
    *(Case(tool.name, {}, "tool_off") for tool in RADIO_TOOLS),
    # TASK-291: the right to change notes covers all notes, so the group is the
    # whole scope. test_machine_notes.py proves that no call reaches HA.
    Case("notes.set", NOTE, "tool_off"),
    Case("notes.set", NOTE, "tool_off", {"tools__ha": {"level": "admin"}}),
    # TASK-290: the scope of HA gives no right on the automations.
    Case("automation.list", {}, "tool_off", READ_ALL),
    Case(
        "automation.get",
        {"entity_id": "automation.night"},
        "tool_off",
        {"tools__ha": {"automations": {"run": {"all": True}}}},
    ),
    Case(
        "automation.run",
        {"entity_id": "automation.night", "action": "trigger"},
        "scope_denied",
        {"tools__ha": {"automations": {"run": {"entities": ["automation.other"]}}}},
    ),
    # TASK-300: no right on HA opens the config files, and the right does not open
    # the secrets.
    Case("config_files.list", {}, "tool_off", {"tools__ha": {"level": "admin"}}),
    Case("config_files.get", {"path": "configuration.yaml"}, "tool_off", READ_ALL),
    Case(
        "config_files.get",
        {"path": "secrets.yaml"},
        "closed_path",
        {"tools__config_files": True},
    ),
    # Unknown tool names.
    Case("ha.run_anything", {}, "unknown_tool"),
    # TASK-261.5 removed the tools that only the client library called.
    Case("llm.ask", {"question": "Which room?"}, "unknown_tool"),
    Case("knowledge.read", {"path": "MAIN.md"}, "unknown_tool"),
    Case("operator.ask", {"question": "Which room?"}, "unknown_tool"),
    *REVIEW_8_CASES,
    *WORKSPACE_CASES,
    *PEER_CASES,
]


# Tools that cannot get a scope denial, with the test that proves their
# limit. They take no agent or item ID: the executor binds the agent ID, so
# the only out-of-scope form is an extra argument (in CASES).
# ha.find_entities also filters (test_find_entities_returns_only_the_read_scope),
# but it has a denial case: states_unavailable.
FILTER_TOOLS = {
    "peer.list": "test_peer_list_uses_the_invocation_agent",
}
NOT_SCOPE_CODES = {"tool_off", "invalid_arguments", "unknown_tool"}
# Tools whose scope cases are in other tests.
OTHER_TEST_TOOLS = {
    # TASK-158: the pin tools. Their queries filter by the invocation agent;
    # test_pin_tools.py has the scope cases.
    "self.pin",
    "self.unpin",
    "self.list_pins",
}
# Tools whose whole scope is their group: "tool_off" is their scope denial.
GROUP_SCOPE_TOOLS = {
    *(tool.name for tool in (*RADIO_TOOLS, *NOTE_TOOLS)),
    "automation.list",
    "automation.get",
    "config_files.list",
}


def test_every_tool_has_an_out_of_scope_case() -> None:
    names = {tool.name for tool in ALL_TOOLS}
    covered = {case.tool for case in CASES if case.code not in NOT_SCOPE_CODES}
    assert names - covered == set(FILTER_TOOLS) | GROUP_SCOPE_TOOLS | OTHER_TEST_TOOLS
    for test in FILTER_TOOLS.values():
        assert test in globals()
    group_off = {case.tool for case in CASES if case.code == "tool_off"}
    assert group_off >= GROUP_SCOPE_TOOLS


async def _add_services(h: Harness) -> None:
    """Add ``EXTRA_SERVICES`` to the fake HA and reload the registry."""
    for domain, services in EXTRA_SERVICES.items():
        h.ha.services.setdefault(domain, {}).update(services)
    count = h.registry.reload_count
    await h.ha.registry_updated("entity")
    await wait_until(lambda: h.registry.reload_count > count)


async def _peer_agent_for(h: Harness, case: Case) -> Agent:
    """Another live agent named Other, and the probe.

    "peer_unlisted": Other accepts the probe, but the probe does not list
    it. "peer_one_way": the probe lists Other, but Other does not accept
    the probe.
    """
    other = await h.agent(name="Other")
    probe = await h.agent(name="Probe", **case.definition)
    if case.setup == "peer_one_way":
        return await _set_peers(h, probe, send_to=[other.id])
    await _set_peers(h, other, accept_from=[probe.id])
    return probe


async def _agent_for(h: Harness, case: Case) -> Agent:
    if case.setup in {"peer_unlisted", "peer_one_way"}:
        return await _peer_agent_for(h, case)
    changes = dict(case.definition)
    if case.setup == "group":
        # A light group in the kitchen with a member in the lounge.
        h.ha.registry["entity"].append(
            {"entity_id": "light.kitchen_group", "area_id": "kitchen", "labels": []}
        )
        await h.ha.set_state(
            "light.kitchen_group",
            "off",
            {"entity_id": ["light.kitchen", "light.lounge"]},
        )
        count = h.registry.reload_count
        await h.ha.registry_updated("entity")
        await wait_until(
            lambda: (
                h.registry.reload_count > count
                and h.states.get("light.kitchen_group") is not None
            )
        )
    if case.setup == "extra_services":
        await _add_services(h)
    if case.setup == "group_locks":
        await h.ha.set_state("group.locks", "locked", {"entity_id": ["lock.front"]})
        await wait_until(lambda: h.states.get("group.locks") is not None)
    agent = await h.agent(**changes)
    if case.setup == "stale_states":
        # The registry stays current. Only the state cache is not in sync,
        # as after a reconnect before the state reload ends.
        h.states._synced = False
        assert not h.registry.stale
    if case.setup == "own_item":
        h.agent_state.owners["s1"] = agent.id
    await _output_setup(h, case, agent)
    return agent


async def _output_setup(h: Harness, case: Case, agent: Agent) -> None:
    """ "other_output": another agent owns the output room (task-64).
    "own_output": the probe owns the text output room."""
    assert h.outputs is not None
    if case.setup == "other_output":
        other = await h.agent(name="Other", tools__self=True)
        await h.outputs.component.create(other.id, "output", ROOM_OUTPUT)
    if case.setup == "own_output":
        await h.outputs.component.create(agent.id, "output", ROOM_OUTPUT)


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"{c.tool}-{c.code}")
async def test_out_of_scope_call_never_reaches_ha_or_a_store(
    h: Harness, case: Case
) -> None:
    agent = await _agent_for(h, case)
    h.reset()
    result = await h.call(agent, case.tool, case.args)
    assert not result.ok
    assert result.error_code == case.code, result.error
    assert h.ha.ha_commands() == []
    assert h.store_calls() == []
    # No managed output changes, so the link sends nothing (task-64).
    assert h.outputs is not None
    assert h.outputs.published == []
    # Every denied call is in the audit log.
    entries = await h.audit.entries(agent.id)
    assert entries[0].decision == "denied"
    assert entries[0].reason_code == case.code
    assert entries[0].tool == case.tool


# ----------------------------------------------------- permitted calls


@pytest.mark.parametrize(
    ("part", "code"), [("target", "invalid_target"), ("data", "unknown_field")]
)
async def test_scoped_service_refuses_exclude(h: Harness, part: str, code: str) -> None:
    agent = await h.agent(**CONTROL_KITCHEN)
    h.reset()
    args: dict[str, Any] = {
        "domain": "light",
        "service": "turn_on",
        "target": {"entity_id": "light.kitchen"},
        "data": {},
    }
    args[part]["exclude"] = {"entity_id": "light.lounge"}
    result = await h.call(agent, "ha.call_service", args)
    assert result.error_code == code
    assert not h.ha.commands_of("call_service")


async def test_permitted_service_call_sends_explicit_entities(h: Harness) -> None:
    agent = await h.agent(**CONTROL_KITCHEN)
    h.reset()
    result = await h.call(
        agent,
        "ha.call_service",
        {"domain": "light", "service": "turn_on", "target": {"area_id": "kitchen"}},
    )
    assert result.ok, result.error
    [command] = h.ha.commands_of("call_service")
    assert command["target"] == {"entity_id": ["light.kitchen"]}
    entry = (await h.audit.entries(agent.id))[0]
    assert entry.decision == "allowed"
    assert entry.status == "ok"
    assert entry.context_id == result.data["context_id"]
    assert entry.request["target"] == {"entity_id": ["light.kitchen"]}


async def test_read_path_dry_run_runs_the_read(h: Harness) -> None:
    calls: list[dict[str, Any]] = []

    def forecast(_ha: Any, msg: dict[str, Any]) -> dict[str, Any]:
        calls.append(msg)
        return {"context": {"id": "c1"}, "response": {"weather.home": {}}}

    h.ha.handlers["call_service"] = forecast
    agent = await h.agent(**READ_WEATHER)
    h.reset()
    result = await h.call(agent, "ha.call_service", FORECAST, dry_run=True)
    assert result.ok, result.error
    # As for the other read tools, a dry run performs the read.
    assert "dry_run" not in result.data
    assert result.data["response"] == {"weather.home": {}}
    assert len(calls) == 1
    assert await h.audit.entries(agent.id) == []
    # A control-path call in a dry run still stops before HA.
    agent = await h.agent(**CONTROL_KITCHEN)
    result = await h.call(agent, "ha.call_service", CALL, dry_run=True)
    assert result.data["dry_run"] is True
    assert len(calls) == 1


# TASK-248.1: read all, control 4 entities. A control call on a fifth
# entity never reaches HA, by any form of target.
MIXED = {
    "tools__ha": {
        "read": {"all": True},
        "control": {
            "entities": ["light.hall", "light.kitchen", "switch.kettle", "lock.front"]
        },
        "services": {"any": True},
    }
}
FIFTH = "light.bedroom"


@pytest.mark.parametrize(
    ("domain", "service", "target"),
    [
        ("light", "turn_on", {"entity_id": FIFTH}),
        ("light", "turn_on", {"entity_id": ["light.hall", FIFTH]}),
        ("light", "turn_on", {"area_id": "bedroom"}),
        ("light", "turn_on", {"floor_id": "upstairs"}),
        ("light", "turn_on", {"label_id": "quiet"}),
        ("light", "turn_on", {"device_id": DEV_BEDROOM}),
        ("light", "turn_on", None),
        ("homeassistant", "turn_on", {"entity_id": FIFTH}),
        ("homeassistant", "turn_on", {"entity_id": "light.hall"}),
        ("lock", "unlock", {"entity_id": "lock.other"}),
    ],
)
async def test_a_mixed_scope_never_controls_a_read_only_entity(
    h: Harness, domain: str, service: str, target: dict[str, Any] | None
) -> None:
    agent = await h.agent(**MIXED)
    h.reset()
    args: dict[str, Any] = {"domain": domain, "service": service}
    if target is not None:
        args["target"] = target
    result = await h.call(agent, "ha.call_service", args)
    assert not result.ok
    denied = {"out_of_scope", "unknown_entity", "no_target", "indirect_service"}
    assert result.error_code in denied, result.error
    assert h.ha.commands_of("call_service") == []
    entry = (await h.audit.entries(agent.id))[0]
    assert entry.decision == "denied"


async def test_history_reply_is_limited_to_the_checked_entities(h: Harness) -> None:
    agent = await h.agent(**READ_HALL)
    h.reset()
    result = await h.call(
        agent,
        "ha.get_history",
        {"entity_ids": ["light.hall"], "start": "2026-11-01T00:00:00Z"},
    )
    assert result.ok, result.error
    # The tool reads the period in pages (TASK-188).
    pages = h.ha.ha_commands()
    assert pages
    assert all(page["entity_ids"] == ["light.hall"] for page in pages)
    # FakeHA replies with every entity. The tool drops the others.
    assert set(result.data) == {"light.hall"}


async def test_find_entities_returns_only_the_read_scope(h: Harness) -> None:
    agent = await h.agent(tools__ha={"level": "read", "scope": {"areas": ["kitchen"]}})
    result = await h.call(agent, "ha.find_entities", {})
    assert result.ok, result.error
    assert {r["entity_id"] for r in result.data} == {"light.kitchen", "switch.kettle"}
    result = await h.call(agent, "ha.find_entities", {"area_id": "lounge"})
    assert result.data == []


async def test_an_area_read_scope_does_not_read_a_hidden_member(h: Harness) -> None:
    """TASK-133: the read scope of an area keeps the HA target rules. A
    hidden entity of the area stays out, and the denial names the route:
    the entity ID. The call never reaches HA."""
    h.ha.registry["entity"].append(
        {
            "area_id": None,
            "labels": [],
            "entity_category": None,
            "entity_id": "sensor.lounge_hidden",
            "device_id": DEV_THERMO,
            "hidden_by": "integration",
            "disabled_by": None,
        }
    )
    count = h.registry.reload_count
    await h.ha.registry_updated("entity")
    await wait_until(lambda: h.registry.reload_count > count)
    agent = await h.agent(tools__ha={"level": "read", "scope": {"areas": ["lounge"]}})
    h.reset()
    result = await h.call(agent, "ha.get_state", {"entity_id": "sensor.lounge_hidden"})
    assert result.error_code == "out_of_scope", result
    assert "by its entity ID" in (result.error or "")
    history = await h.call(
        agent,
        "ha.get_history",
        {
            "entity_ids": ["sensor.lounge_hidden"],
            "start": "2026-12-01T00:00:00+00:00",
            "end": "2026-12-01T01:00:00+00:00",
        },
    )
    assert history.error_code == "out_of_scope", history
    assert h.ha.ha_commands() == []
    listed = await h.agent(
        tools__ha={
            "level": "read",
            "scope": {"areas": ["lounge"], "entities": ["sensor.lounge_hidden"]},
        }
    )
    allowed = await h.call(
        listed, "ha.get_state", {"entity_id": "sensor.lounge_hidden"}
    )
    assert allowed.error_code != "out_of_scope", allowed


async def test_a_list_with_an_id_outside_the_scope_reads_nothing(h: Harness) -> None:
    """Task-53: one ID outside the scope refuses the whole call. The error
    names only the outside ID, and no state of the list reaches the agent."""
    agent = await h.agent(**READ_HALL)
    h.reset()
    result = await h.call(
        agent, "ha.get_state", {"entity_id": ["light.hall", "light.kitchen"]}
    )
    assert not result.ok
    assert result.error_code == "out_of_scope"
    assert result.error is not None
    assert "light.kitchen" in result.error
    assert "light.hall" not in result.error
    assert result.data is None
    assert h.ha.ha_commands() == []
    [entry] = await h.audit.entries(agent.id)
    assert entry.decision == "denied"
    assert entry.reason_code == "out_of_scope"


async def _set_peers(
    h: Harness,
    agent: Agent,
    *,
    send_to: list[str] | None = None,
    accept_from: list[str] | None = None,
) -> Agent:
    data = agent.definition.to_data()
    if send_to is not None:
        data["peers"]["send_to"] = send_to
    if accept_from is not None:
        data["peers"]["accept_from"] = accept_from
    return await h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))


# ------------------------------------------------------------ admin


async def test_admin_change_keeps_the_previous_version(h: Harness) -> None:
    old = {"id": "guest", "name": "Guest mode", "icon": None}
    h.ha.handlers["input_boolean/list"] = lambda _ha, _msg: [old]
    h.ha.handlers["input_boolean/update"] = lambda _ha, msg: {
        **old,
        "name": msg["name"],
    }
    agent = await h.agent(tools__ha={"level": "admin"})
    result = await h.call(
        agent,
        "ha.admin_change",
        {
            "command": {
                "type": "input_boolean/update",
                "input_boolean_id": "guest",
                "name": "Guests",
            }
        },
    )
    assert result.ok, result.error
    entry = (await h.audit.entries(agent.id))[0]
    assert entry.previous == old
    assert entry.status == "ok"
    assert entry.level == "admin"


async def test_admin_change_fails_closed_without_previous_version(h: Harness) -> None:
    agent = await h.agent(tools__ha={"level": "admin"})
    # FakeHA has no handler for input_number/list, so the reader fails.
    h.reset()
    result = await h.call(
        agent,
        "ha.admin_change",
        {"command": {"type": "input_number/delete", "input_number_id": "x"}},
    )
    assert result.error_code == "previous_unavailable"
    assert h.ha.commands_of("input_number/delete") == []


# ------------------------------------------------------ audit, dry run


async def test_no_ha_call_when_the_audit_write_fails(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_args: Any, **_kwargs: Any) -> int:
        raise OSError(28, "disk full")

    monkeypatch.setattr(h.audit, "begin", broken)
    agent = await h.agent(**CONTROL_KITCHEN)
    h.reset()
    result = await h.call(
        agent,
        "ha.call_service",
        {
            "domain": "light",
            "service": "turn_on",
            "target": {"entity_id": "light.kitchen"},
        },
    )
    assert result.error_code == "audit_failed"
    assert h.ha.ha_commands() == []


async def test_failed_ha_call_is_recorded(h: Harness) -> None:
    from helpers.fake_ha import FakeCommandError  # noqa: PLC0415

    def fail(_ha: FakeHA, _msg: dict[str, Any]) -> None:
        raise FakeCommandError("home_assistant_error", "device offline")

    h.ha.handlers["call_service"] = fail
    agent = await h.agent(**CONTROL_KITCHEN)
    result = await h.call(
        agent,
        "ha.call_service",
        {
            "domain": "light",
            "service": "turn_on",
            "target": {"entity_id": "light.kitchen"},
        },
    )
    assert result.error_code == "ha_error"
    entry = (await h.audit.entries(agent.id))[0]
    assert entry.status == "error"
    assert "device offline" in (entry.error or "")


async def test_dry_run_checks_and_records_but_does_not_call(h: Harness) -> None:
    agent = await h.agent(**CONTROL_KITCHEN)
    h.reset()
    args = {
        "domain": "light",
        "service": "turn_on",
        "target": {"entity_id": "light.kitchen"},
    }
    result = await h.call(agent, "ha.call_service", args, dry_run=True)
    assert result.ok
    assert result.data["dry_run"] is True
    assert h.ha.ha_commands() == []
    assert (await h.audit.entries(agent.id))[0].status == "dry_run"
    # A dry run still denies an out-of-scope call.
    args["target"] = {"entity_id": "light.hall"}
    result = await h.call(agent, "ha.call_service", args, dry_run=True)
    assert result.error_code == "out_of_scope"


CALL = {
    "domain": "light",
    "service": "turn_on",
    "target": {"entity_id": "light.kitchen"},
}


async def test_cancelled_call_finishes_its_audit_row(h: Harness) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def hang(_ha: FakeHA, _msg: dict[str, Any]) -> None:
        started.set()
        await release.wait()

    h.ha.handlers["call_service"] = hang
    agent = await h.agent(**CONTROL_KITCHEN)
    task = asyncio.create_task(h.call(agent, "ha.call_service", CALL))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    entry = (await h.audit.entries(agent.id))[0]
    release.set()
    assert entry.status == "error"
    assert entry.error == "the invocation was cancelled"


async def test_stale_registry_denies_and_reload_resolves_again(h: Harness) -> None:
    agent = await h.agent(**CONTROL_KITCHEN)
    hall = {
        "domain": "light",
        "service": "turn_on",
        "target": {"entity_id": "light.hall"},
    }
    assert (await h.call(agent, "ha.call_service", hall)).error_code == "out_of_scope"

    # The user moves light.hall into the kitchen.
    for entry in h.ha.registry["entity"]:
        if entry["entity_id"] == "light.hall":
            entry["area_id"] = "kitchen"
    count = h.registry.reload_count
    await h.ha.registry_updated("entity")
    await wait_until(lambda: h.registry.reload_count > count)
    h.reset()
    result = await h.call(agent, "ha.call_service", hall)
    assert result.ok, result.error

    # HA goes away: the registry is stale and the check fails closed.
    await h.ha.restart()
    await wait_until(lambda: h.registry.stale)
    h.reset()
    result = await h.call(agent, "ha.call_service", hall)
    assert result.error_code == "registry_unavailable"
    assert h.ha.ha_commands() == []


# ------------------------------------------------ review-8 regressions


# ------------------------------------------------------------ task-36


@pytest.mark.parametrize("first", ["ha.admin_change", "ha.call_service"])
async def test_admin_changes_share_one_limit(h: Harness, first: str) -> None:
    agent = await h.agent(tools__ha={"admin": True}, guardrails__max_ha_changes=1)
    h.ha.handlers["input_boolean/list"] = lambda _ha, _msg: [{"id": "guest"}]
    h.ha.handlers["input_boolean/update"] = lambda _ha, _msg: {}
    changes: dict[str, dict[str, Any]] = {
        "ha.admin_change": {
            "command": {
                "type": "input_boolean/update",
                "input_boolean_id": "guest",
                "name": "Guests",
            }
        },
        "ha.call_service": {
            "domain": "light",
            "service": "turn_on",
            "target": {"entity_id": "light.hall"},
        },
    }
    assert (await h.call(agent, first, changes[first])).ok
    h.reset()
    for tool, args in changes.items():
        denied = await h.call(agent, tool, args)
        assert denied.error_code == "rate_limited"
    assert not h.ha.commands_of("call_service")
    assert not h.ha.commands_of("input_boolean/update")
    assert not h.ha.commands_of("input_boolean/list")
    assert (
        await h.call(
            agent, "ha.admin_read", {"command": {"type": "config/floor_registry/list"}}
        )
    ).ok


async def test_peer_list_uses_the_invocation_agent(h: Harness) -> None:
    """Task-55: an agent lists only the peers of its own core."""
    first = await h.agent(name="First", tools__peer=True)
    second = await h.agent(name="Second", tools__peer=True)
    third = await h.agent(name="Third")
    first = await _set_peers(h, first, send_to=[third.id])
    await _set_peers(h, third, accept_from=[first.id])
    h.reset()
    own = await h.call(first, "peer.list", {})
    other = await h.call(second, "peer.list", {})
    assert own.ok, own.error
    assert own.data["send_to"] == [{"id": third.id, "name": "Third", "status": "ok"}]
    assert other.data["send_to"] == []
    assert other.data["accept_from"] == []
    assert h.store_calls() == []
