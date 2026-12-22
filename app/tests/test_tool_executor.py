"""The tool executor with FakeHA and fake stores.

The main test is ``test_out_of_scope_call_never_reaches_ha_or_a_store``. It
runs a table of out-of-scope calls for every registered tool, and fails if a
tool has no case. For each call it proves three things: the executor denies
the call, FakeHA receives no command, and no fake store receives a call.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.harness.descriptor import Feature
from hagent_app.tools.radio_tools import RADIO_TOOLS
from helpers.fake_ha import FakeHA
from helpers.home import DEV_BEDROOM, DEV_THERMO
from helpers.other_kind import other_kind
from helpers.tools import ALL_TOOLS, Harness, harness
from helpers.wait import wait_until

OTHER_STORE = "f" * 32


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
    # "other_store": attach the private store of another agent, read only.
    # "other_owner": the item belongs to another agent.
    setup: str = ""


def one_per_code(cases: list[Case]) -> list[Case]:
    """The first case of each error code, in the order of ``cases``.

    A test that runs the cases through another caller of the executor uses
    this sample. The full set runs in this file and in
    ``test_code_calls.py``."""
    seen: set[str] = set()
    sample = []
    for case in cases:
        if case.code not in seen:
            seen.add(case.code)
            sample.append(case)
    return sample


READ_HALL = {"tools__ha": {"level": "read", "scope": {"entities": ["light.hall"]}}}
CONTROL_KITCHEN = {"tools__ha": {"level": "control", "scope": {"areas": ["kitchen"]}}}
SELF_READ_HALL = {"tools__self": True, **READ_HALL}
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


SELF_CONTROL_KITCHEN = {"tools__self": True, **CONTROL_KITCHEN}

# Task-51.3: a chat model outside the core, a decision model and a
# model-call handler action.
STRONG = {"provider": "openai", "model": "gpt-strong"}
DECIDER = {"provider": "openai", "model": "gpt-6-luna"}
DECIDE_ACTION: dict[str, Any] = {
    "type": "decision",
    "questions": [{"type": "yes_no", "name": "warm", "text": "Is it warm?"}],
}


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
    Case(
        "knowledge.read",
        {"store_id": OTHER_STORE, "path": "data.csv", "output_file": "d.csv"},
        "store_not_attached",
    ),
    Case(
        "knowledge.list",
        {"store_id": OTHER_STORE, "output_file": "items.csv"},
        "store_not_attached",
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

# The operator tools (TASK-86): no built-in harness has them.
OPERATOR_CASES = [
    Case("operator.ask", {"question": "Which room?"}, "tool_off"),
    Case(
        "operator.request_call",
        {"tool": "ha.get_state", "arguments": {"entity_id": "light.hall"}},
        "tool_off",
    ),
]

# Forks (task-58): the fork runs as the invocation agent. A refused start
# never reaches the router.
SELF = {"tools__self": True}

ROOM_OUTPUT = {"key": "room", "name": "Room", "platform": "sensor"}
SELF_ONLY = {"tools__self": True}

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
    # knowledge
    Case("knowledge.list", {"store_id": OTHER_STORE}, "store_not_attached"),
    Case(
        "knowledge.read",
        {"store_id": OTHER_STORE, "path": "MAIN.md"},
        "store_not_attached",
    ),
    Case(
        "knowledge.read",
        {"store_id": "<own>", "path": "notes/../../other/MAIN.md"},
        "invalid_arguments",
    ),
    Case(
        "knowledge.read",
        {"store_id": "<own>", "path": "a//b.md"},
        "invalid_arguments",
    ),
    Case(
        "knowledge.write",
        {"store_id": "<own>", "path": "..\\x.md", "mode": "create", "content": "x"},
        "invalid_arguments",
    ),
    Case(
        "knowledge.delete",
        {"store_id": "<own>", "path": "./MAIN.md"},
        "invalid_arguments",
    ),
    Case(
        "knowledge.search",
        {"query": "boiler", "store_ids": [OTHER_STORE]},
        "store_not_attached",
    ),
    Case(
        "knowledge.write",
        {"store_id": "<other>", "path": "a.md", "mode": "create", "content": "x"},
        "read_only",
        setup="other_store",
    ),
    Case(
        "knowledge.write",
        {"store_id": OTHER_STORE, "path": "a.md", "mode": "create", "content": "x"},
        "store_not_attached",
    ),
    Case(
        "knowledge.delete",
        {"store_id": "<other>", "path": "a.md"},
        "read_only",
        setup="other_store",
    ),
    Case("knowledge.list", {}, "tool_off", {"tools__knowledge": False}),
    # TASK-254.3: the radio tools have the group as their whole scope.
    *(Case(tool.name, {}, "tool_off") for tool in RADIO_TOOLS),
    # Unknown tool names.
    Case("ha.run_anything", {}, "unknown_tool"),
    *REVIEW_8_CASES,
    *WORKSPACE_CASES,
    *PEER_CASES,
    *OPERATOR_CASES,
]


# Tools that cannot get a scope denial, with the test that proves their
# limit. They take no agent or item ID: the executor binds the agent ID, so
# the only out-of-scope form is an extra argument (in CASES).
# ha.find_entities also filters (test_find_entities_returns_only_the_read_scope),
# but it has a denial case: states_unavailable.
FILTER_TOOLS = {
    "peer.list": "test_peer_list_uses_the_invocation_agent",
    "llm.list_models": "test_llm_list_models_reads_the_catalogue_with_no_model_call",
}
NOT_SCOPE_CODES = {"tool_off", "invalid_arguments", "unknown_tool", "tool_removed"}
# Tools whose scope cases run from the code of a code agent (task-66.5):
# test_code_calls.py and test_code_llm.py. The model scope of llm.ask and
# llm.decide is the allowed models, which the providers component checks
# before each request (TASK-157).
CODE_ONLY_TOOLS = {
    "llm.ask",
    "llm.decide",
    "operator.ask",
    "operator.request_call",
    # TASK-158: the pin tools. Their queries filter by the invocation agent;
    # test_pin_tools.py has the scope cases.
    "self.pin",
    "self.unpin",
    "self.list_pins",
}
# Tools whose whole scope is their group: "tool_off" is their scope denial.
GROUP_SCOPE_TOOLS = {tool.name for tool in RADIO_TOOLS}


def test_every_tool_has_an_out_of_scope_case() -> None:
    names = {tool.name for tool in ALL_TOOLS}
    covered = {case.tool for case in CASES if case.code not in NOT_SCOPE_CODES}
    assert names - covered == set(FILTER_TOOLS) | GROUP_SCOPE_TOOLS | CODE_ONLY_TOOLS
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
    agent = await _case_agent(h, case)
    if case.args.get("store_id") == "<own>":
        # A code agent has no private store (TASK-98): attach a shared store
        # of its type, read and write.
        own = await h.store(agent.definition.kind, "own")
        definition = agent.definition.to_data()
        definition["knowledge"] = [{"store_id": own, "access": "read_write"}]
        return await h.agents.update(
            agent.id, AgentDefinition.from_json(json.dumps(definition))
        )
    return agent


async def _case_agent(h: Harness, case: Case) -> Agent:
    if case.setup in {"peer_unlisted", "peer_one_way"}:
        return await _peer_agent_for(h, case)
    changes = dict(case.definition)
    if case.setup == "other_store":
        # An agent attaches only stores of its own type (TASK-231.6).
        other = await h.store(changes.get("kind", "code"), "other")
        own = await h.agent(name="Probe", **changes)
        definition = own.definition.to_data()
        definition["knowledge"] = [{"store_id": other, "access": "read"}]
        return await h.agents.update(
            own.id, AgentDefinition.from_json(json.dumps(definition))
        )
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


def _resolve_args(agent: Agent, args: dict[str, Any]) -> dict[str, Any]:
    if args.get("store_id") in {"<own>", "<other>"}:
        # The one attached store: read and write for "<own>", read only for
        # "<other>".
        [attached] = agent.definition.knowledge
        return {**args, "store_id": attached.store_id}
    return args


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"{c.tool}-{c.code}")
async def test_out_of_scope_call_never_reaches_ha_or_a_store(
    h: Harness, case: Case
) -> None:
    agent = await _agent_for(h, case)
    args = _resolve_args(agent, case.args)
    h.reset()
    result = await h.call(agent, case.tool, args)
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


async def test_a_call_too_large_for_ha_has_its_own_code(h: Harness) -> None:
    """Each harness calls HA through the executor: a code agent and a pipeline
    see this code, and the shared connection stays up (TASK-210.31)."""
    agent = await h.agent(**CONTROL_KITCHEN)
    h.reset()
    call = {
        "domain": "light",
        "service": "turn_on",
        "target": {"entity_id": "light.kitchen"},
    }
    data = {"effect": "\x7f" * (4 * 1024 * 1024)}
    result = await h.call(agent, "ha.call_service", {**call, "data": data})
    assert (result.ok, result.error_code) == (False, "too_large")
    assert h.ha.commands_of("call_service") == []
    entry = (await h.audit.entries(agent.id))[0]
    assert entry.status == "error"
    assert (await h.call(agent, "ha.call_service", call)).ok
    assert h.client.connect_count == 1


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


async def test_read_level_calls_a_response_only_service(h: Harness) -> None:
    calls: list[dict[str, Any]] = []

    def forecast(_ha: Any, msg: dict[str, Any]) -> dict[str, Any]:
        calls.append(msg)
        return {"context": {"id": "c1"}, "response": {"weather.home": {"f": [1]}}}

    h.ha.handlers["call_service"] = forecast
    agent = await h.agent(**READ_WEATHER)
    h.reset()
    result = await h.call(agent, "ha.call_service", FORECAST)
    assert result.ok, result.error
    assert result.data["response"] == {"weather.home": {"f": [1]}}
    [call] = calls
    assert call["domain"] == "weather"
    assert call["service"] == "get_forecasts"
    assert call["return_response"] is True
    assert call["target"] == {"entity_id": ["weather.home"]}
    # A read-path call is a read: no audit row as a change to HA.
    assert await h.audit.entries(agent.id) == []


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


async def test_services_list_adds_a_response_only_service(h: Harness) -> None:
    await _add_services(h)
    calls: list[dict[str, Any]] = []

    def reply(_ha: Any, msg: dict[str, Any]) -> dict[str, Any]:
        calls.append(msg)
        return {"context": {"id": "c1"}, "response": {"ok": True}}

    h.ha.handlers["call_service"] = reply
    agent = await h.agent(
        tools__ha={
            "level": "read",
            "scope": {"entities": ["custom_x.box", "calendar.main"]},
            "services": ["custom_x.get_data"],
        }
    )
    h.reset()
    result = await h.call(
        agent, "ha.call_service", _ro_call("custom_x.box", "get_data")
    )
    assert result.ok, result.error
    # The list adds to the built-in allowlist, it does not replace it.
    result = await h.call(
        agent, "ha.call_service", _ro_call("calendar.main", "get_events")
    )
    assert result.ok, result.error
    assert [c["domain"] for c in calls] == ["custom_x", "calendar"]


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


async def test_a_mixed_scope_controls_its_entities_and_reads_all(h: Harness) -> None:
    agent = await h.agent(**MIXED)
    h.reset()
    for entity in ("light.hall", "lock.front"):
        domain = entity.split(".", 1)[0]
        service = "turn_on" if domain == "light" else "unlock"
        call = {"domain": domain, "service": service, "target": {"entity_id": entity}}
        assert (await h.call(agent, "ha.call_service", call)).ok
    # The area holds an entity that is read only; the check sends only the
    # controlled light of the domain.
    call = {"domain": "light", "service": "turn_on", "target": {"area_id": "kitchen"}}
    assert (await h.call(agent, "ha.call_service", call)).ok
    commands = h.ha.commands_of("call_service")
    assert len(commands) == 3
    assert commands[-1]["target"] == {"entity_id": ["light.kitchen"]}
    read = await h.call(agent, "ha.get_state", {"entity_id": FIFTH})
    assert read.ok, read.error


async def test_an_old_output_converts_to_a_control_entity(h: Harness) -> None:
    """An old definition with outputs loads with the outputs as control
    entities (TASK-248.1): the call passes on the control path."""
    agent = await h.agent(outputs=["input_boolean.guest"])
    result = await h.call(
        agent,
        "ha.call_service",
        {
            "domain": "input_boolean",
            "service": "turn_on",
            "target": {"entity_id": "input_boolean.guest"},
        },
    )
    assert result.ok, result.error
    assert h.ha.states["input_boolean.guest"]["state"] == "on"
    entry = (await h.audit.entries(agent.id))[0]
    assert entry.level == "control"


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


async def test_find_entities_by_area_finds_hidden_members(h: Harness) -> None:
    """TASK-132: the area filter uses area membership, not target rules."""
    entities = h.ha.registry["entity"]
    base: dict[str, Any] = {"area_id": None, "labels": [], "entity_category": None}
    entities.append(
        {
            **base,
            "entity_id": "sensor.lounge_hidden",
            "device_id": DEV_THERMO,
            "hidden_by": "integration",
            "disabled_by": None,
        }
    )
    entities.append(
        {
            **base,
            "entity_id": "sensor.lounge_disabled",
            "device_id": DEV_THERMO,
            "hidden_by": None,
            "disabled_by": "user",
        }
    )
    for entry in entities:
        if entry["entity_id"] == "sensor.lounge_temp":
            # Its own area wins over the device area.
            entry["area_id"] = "bedroom"
    count = h.registry.reload_count
    await h.ha.registry_updated("entity")
    await wait_until(lambda: h.registry.reload_count > count)
    agent = await h.agent(tools__ha={"level": "read", "scope": {"all": True}})
    result = await h.call(agent, "ha.find_entities", {"area_id": "lounge"})
    assert result.ok, result.error
    found = {r["entity_id"] for r in result.data}
    assert "sensor.lounge_hidden" in found
    assert "climate.lounge" in found
    assert "sensor.lounge_disabled" not in found
    assert "sensor.lounge_temp" not in found
    result = await h.call(agent, "ha.find_entities", {"area_id": "bedroom"})
    assert {r["entity_id"] for r in result.data} == {
        "light.bedroom",
        "sensor.lounge_temp",
    }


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


async def test_get_state_reads_the_cache(h: Harness) -> None:
    agent = await h.agent(**READ_HALL)
    result = await h.call(agent, "ha.get_state", {"entity_id": "light.hall"})
    assert result.ok
    assert result.data["state"] == "off"


async def test_get_state_reads_a_list_of_entities(h: Harness) -> None:
    """Task-53: one call reads many states, in the order of the request."""
    agent = await h.agent(tools__ha={"level": "read", "scope": {"all": True}})
    h.reset()
    ids = ["switch.kettle", "light.hall", "sensor.unknown", "light.hall"]
    result = await h.call(agent, "ha.get_state", {"entity_id": ids})
    assert result.ok, result.error
    states = result.data["states"]
    assert [s["entity_id"] for s in states] == [
        "switch.kettle",
        "light.hall",
        "sensor.unknown",
    ]
    hall = await h.call(agent, "ha.get_state", {"entity_id": "light.hall"})
    assert states[1] == hall.data
    assert states[2] == {"entity_id": "sensor.unknown", "state": None}
    assert h.ha.ha_commands() == []
    # A list of one still gives the list form.
    one = await h.call(agent, "ha.get_state", {"entity_id": ["light.hall"]})
    assert one.data == {"states": [hall.data]}


async def test_get_state_projects_attributes_and_times(h: Harness) -> None:
    """Task-53: ``attributes`` and ``times`` make each state smaller."""
    agent = await h.agent(tools__ha={"level": "read", "scope": {"all": True}})
    await h.ha.set_state(
        "sensor.room_temp", "21.5", {"unit_of_measurement": "°C", "icon": "x"}
    )
    await wait_until(lambda: h.states.get("sensor.room_temp") is not None)
    full = await h.call(agent, "ha.get_state", {"entity_id": "sensor.room_temp"})
    assert full.ok, full.error
    keys = await h.call(
        agent,
        "ha.get_state",
        {"entity_id": "sensor.room_temp", "attributes": ["unit_of_measurement", "no"]},
    )
    assert keys.data == {**full.data, "attributes": {"unit_of_measurement": "°C"}}
    bare = await h.call(
        agent,
        "ha.get_state",
        {"entity_id": ["sensor.room_temp", "sensor.gone"], "attributes": False},
    )
    hall_less = {k: v for k, v in full.data.items() if k != "attributes"}
    assert bare.data == {
        "states": [hall_less, {"entity_id": "sensor.gone", "state": None}]
    }
    plain = await h.call(
        agent,
        "ha.get_state",
        {"entity_id": ["sensor.room_temp"], "attributes": False, "times": False},
    )
    assert plain.data == {
        "states": [{"entity_id": "sensor.room_temp", "state": "21.5"}]
    }
    for bad in ("x", [""], [f"k{n}" for n in range(51)]):
        refused = await h.call(
            agent, "ha.get_state", {"entity_id": "sensor.room_temp", "attributes": bad}
        )
        assert refused.error_code == "invalid_arguments", bad


async def test_a_projected_bulk_read_stays_under_the_summary_threshold(
    h: Harness,
) -> None:
    """Task-53: 50 typical sensors with no attributes and no times give a
    result well under the summary threshold (4000 characters). With the
    times, or with all attributes, the result passes it."""
    agent = await h.agent(tools__ha={"level": "read", "scope": {"all": True}})
    ids = [f"sensor.room_{n:02d}_temperature" for n in range(50)]
    for entity_id in ids:
        await h.ha.set_state(
            entity_id,
            "21.5",
            {
                "unit_of_measurement": "°C",
                "device_class": "temperature",
                "state_class": "measurement",
                "friendly_name": entity_id.split(".")[1].replace("_", " "),
            },
        )
    await wait_until(lambda: all(h.states.get(e) is not None for e in ids))

    async def size(**options: Any) -> int:
        result = await h.call(agent, "ha.get_state", {"entity_id": ids, **options})
        assert result.ok, result.error
        assert [x["state"] for x in result.data["states"]] == ["21.5"] * len(ids)
        return len(json.dumps(result.to_data(), ensure_ascii=False))

    assert await size(attributes=False, times=False) < 3500
    assert await size(attributes=False) > 4000
    assert await size() > 4000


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


async def test_read_tools_return_last_reported(h: Harness) -> None:
    """Task-41: the tools show the last report, also of an unchanged value."""
    agent = await h.agent(**READ_HALL)
    before = h.states.get("light.hall")
    assert before is not None
    await asyncio.sleep(0.01)
    # The same value again: HA moves only last_reported.
    await h.ha.set_state("light.hall", before.state, dict(before.attributes))
    await h.states.refresh_reported()
    after = h.states.get("light.hall")
    assert after is not None
    assert after.last_reported > before.last_reported
    # The description says that the value can be one refresh interval late.
    [get_state] = [t for t in ALL_TOOLS if t.name == "ha.get_state"]
    assert "up to one refresh interval late" in get_state.description
    result = await h.call(agent, "ha.get_state", {"entity_id": "light.hall"})
    assert result.ok, result.error
    assert result.data["last_reported"] == after.last_reported.isoformat()
    assert result.data["last_updated"] == before.last_updated.isoformat()
    assert result.data["last_changed"] == before.last_changed.isoformat()
    result = await h.call(agent, "ha.find_entities", {})
    assert result.ok, result.error
    assert result.data == [
        {
            "entity_id": "light.hall",
            "name": before.attributes.get("friendly_name"),
            "state": before.state,
            "last_reported": after.last_reported.isoformat(),
        }
    ]
    # An entity outside the scope never reaches the agent.
    h.reset()
    result = await h.call(agent, "ha.get_state", {"entity_id": "light.kitchen"})
    assert not result.ok
    assert result.error is not None
    assert "light.kitchen" not in json.dumps(result.data)
    assert h.ha.ha_commands() == []


async def test_knowledge_search_passes_only_attached_stores(h: Harness) -> None:
    store = await h.store("code", "notes")
    agent = await h.agent(knowledge=[{"store_id": store, "access": "read_write"}])
    result = await h.call(agent, "knowledge.search", {"query": "boiler"})
    assert result.ok, result.error
    assert h.knowledge.calls == [("search", (store,), "boiler", agent.id)]
    result = await h.call(
        agent,
        "knowledge.write",
        {
            "store_id": store,
            "path": "notes.md",
            "mode": "create",
            "content": "x",
        },
    )
    assert result.ok
    assert h.knowledge.calls[-1] == ("write", store, "notes.md", agent.id)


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


@pytest.fixture
def library_kind() -> Iterator[str]:
    """A harness kind that calls the tools of the client library."""
    with other_kind(Feature.CLIENT_LIBRARY) as kind:
        yield kind


async def test_the_operator_tools_answer_that_they_are_gone(
    h: Harness, library_kind: str
) -> None:
    """TASK-158, TASK-159: a kind with the client library gets
    ``tool_removed`` from the old operator tools."""
    agent = await h.agent(kind=library_kind)
    h.reset()
    for case in OPERATOR_CASES:
        result = await h.call(agent, case.tool, case.args)
        assert result.error_code == "tool_removed"
    assert h.ha.ha_commands() == []


async def test_llm_list_models_reads_the_catalogue_with_no_model_call(
    h: Harness, library_kind: str
) -> None:
    """TASK-157: the model list is read only. It passes the filters to the
    catalogue and makes no model call."""
    agent = await h.agent(kind=library_kind)
    h.reset()
    result = await h.call(
        agent,
        "llm.list_models",
        {"provider": "openai", "text": "gpt-6", "reasoning": True, "limit": 5},
    )
    assert result.ok, result.error
    assert result.data["models"][0]["model"] == "gpt-6-luna"
    assert h.models.listed == [("openai", "gpt-6", True, 5)]
    # TASK-222: the usage window and the purpose filter pass through.
    assert h.models.listed_usage == [("7d", None)]
    again = await h.call(
        agent, "llm.list_models", {"usage": "30d", "purpose": "code_sub_agent"}
    )
    assert again.ok, again.error
    assert h.models.listed_usage[-1] == ("30d", "code_sub_agent")
    bad = await h.call(agent, "llm.list_models", {"usage": "1d"})
    assert bad.error_code == "invalid_arguments"
    # TASK-226: the sort passes through; no sort keeps the catalogue order.
    assert h.models.listed_sort == [None, None]
    for sort in ("price", "tier"):
        sorted_ = await h.call(agent, "llm.list_models", {"sort": sort})
        assert sorted_.ok, sorted_.error
        assert h.models.listed_sort[-1] == sort
    wrong = await h.call(agent, "llm.list_models", {"sort": "name"})
    assert wrong.error_code == "invalid_arguments"
    assert h.models.calls == []
    assert h.store_calls() == []
    assert h.ha.ha_commands() == []


async def test_store_tools_report_a_missing_store(tmp_path: Path) -> None:
    async with harness(tmp_path) as h:
        object.__setattr__(h.executor._env, "knowledge", None)
        agent = await h.agent()
        result = await h.call(agent, "knowledge.list", {})
        assert not result.ok
        assert result.error_code == "unavailable"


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


async def test_admin_service_call_keeps_previous_states(h: Harness) -> None:
    agent = await h.agent(tools__ha={"level": "admin"})
    result = await h.call(
        agent,
        "ha.call_service",
        {"domain": "light", "service": "turn_on", "target": {"area_id": "kitchen"}},
    )
    assert result.ok, result.error
    entry = (await h.audit.entries(agent.id))[0]
    assert set(entry.previous["states"]) == {"light.kitchen", "switch.kettle"}
    assert entry.previous["states"]["light.kitchen"]["state"] == "off"
    # Admin is blanket: the call goes to HA unchanged.
    [command] = h.ha.commands_of("call_service")
    assert command["target"] == {"area_id": "kitchen"}


async def test_admin_read_returns_the_reply(h: Harness) -> None:
    agent = await h.agent(tools__ha={"level": "admin"})
    result = await h.call(
        agent, "ha.admin_read", {"command": {"type": "config/floor_registry/list"}}
    )
    assert result.ok
    assert {f["floor_id"] for f in result.data} == {"ground", "upstairs"}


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


async def test_registry_stays_stale_until_the_reload_ends(h: Harness) -> None:
    """An update event marks the snapshot stale at once, before the reload."""
    release = asyncio.Event()

    async def slow_list(_ha: FakeHA, _msg: dict[str, Any]) -> list[Any]:
        await release.wait()
        return list(h.ha.registry["entity"])

    h.ha.handlers["config/entity_registry/list"] = slow_list
    agent = await h.agent(**CONTROL_KITCHEN)
    await h.ha.registry_updated("entity")
    await wait_until(lambda: h.registry.stale)
    h.reset()
    result = await h.call(agent, "ha.call_service", CALL)
    assert result.error_code == "registry_unavailable"
    assert h.ha.commands_of("call_service") == []
    release.set()
    await wait_until(lambda: not h.registry.stale)
    assert (await h.call(agent, "ha.call_service", CALL)).ok


# ------------------------------------------------ review-8 regressions


async def test_state_cache_resync_permits_calls_again(h: Harness) -> None:
    agent = await h.agent(**READ_HALL)
    h.states._synced = False
    result = await h.call(agent, "ha.get_state", {"entity_id": "light.hall"})
    assert result.error_code == "states_unavailable"
    await h.ha.drop()
    await wait_until(lambda: not h.states.stale and not h.registry.stale)
    result = await h.call(agent, "ha.get_state", {"entity_id": "light.hall"})
    assert result.ok, result.error


# ------------------------------------------------------------ task-36
