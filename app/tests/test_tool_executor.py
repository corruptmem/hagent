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
from hagent_app.tools import ALL_TOOLS
from hagent_app.tools.manage import MANAGE_TOOLS
from hagent_app.tools.manage_change import MANAGE_CHANGE_TOOLS
from helpers.fake_ha import FakeHA
from helpers.home import DEV_THERMO
from helpers.legacy import with_legacy_private_store
from helpers.tools import Harness, RecordingGate, harness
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

ADMIN_LOCK_APPROVAL = {
    "tools__ha": {"level": "admin"},
    "approval": {"entities": ["lock.front"]},
}

# Regressions for review-8 (security review of task-8). Each one was a
# working bypass before the fix.
# A turn of another agent, for memory.read_turn.
OTHER_TURN = "a" * 32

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
    # Finding 4: rule and schedule specs, and unchecked subscription keys.
    Case(
        "self.create",
        {
            "kind": "rule",
            "spec": {
                "trigger": {"entity_id": "lock.front"},
                "action": {
                    "service": "lock.unlock",
                    "target": {"entity_id": "lock.front"},
                },
            },
        },
        "invalid_spec",
        SELF_READ_HALL,
    ),
    # Schedule specs (task-15): strict model, limits from the definition.
    Case(
        "self.create",
        {"kind": "trigger", "spec": {"cron": "* * * * *"}},
        "invalid_spec",
        SELF_READ_HALL,
    ),
    Case(
        "self.create",
        {
            "kind": "trigger",
            "spec": {"type": "time", "cron": "0 4 * * *", "entity_id": "lock.front"},
        },
        "invalid_spec",
        SELF_READ_HALL,
    ),
    Case(
        "self.create",
        {"kind": "trigger", "spec": {"type": "time", "delay_seconds": 5}},
        "min_interval",
        SELF_READ_HALL,
    ),
    Case(
        "self.create",
        {
            "kind": "trigger",
            "spec": {"type": "time", "at": "2030-01-01T00:00:00"},
        },
        "invalid_spec",
        SELF_READ_HALL,
    ),
    Case(
        "self.create",
        {"kind": "trigger", "spec": {"type": "time", "cron": "0 4 1 * 1"}},
        "invalid_spec",
        SELF_READ_HALL,
    ),
    Case(
        "self.update",
        {
            "kind": "trigger",
            "item_id": "r1",
            "spec": {"type": "time", "cron": "0 4 * * *"},
        },
        "not_owner",
        SELF_READ_HALL,
        setup="other_owner",
    ),
    Case(
        "self.update",
        {"kind": "rule", "item_id": "r1", "spec": {}},
        "invalid_spec",
        SELF_READ_HALL,
        setup="own_item_r1",
    ),
    Case(
        "self.create",
        {
            "kind": "trigger",
            "spec": {
                "type": "event",
                "entity_ids": ["light.hall"],
                "entity_globs": ["*"],
            },
        },
        "invalid_spec",
        SELF_READ_HALL,
    ),
    Case(
        "self.create",
        {
            "kind": "trigger",
            "spec": {
                "type": "event",
                "entity_ids": ["light.hall"],
                "domains": ["lock"],
            },
        },
        "invalid_spec",
        SELF_READ_HALL,
    ),
    # Finding 6: admin approval by entity, through a group and through data.
    Case(
        "ha.call_service",
        {"domain": "lock", "service": "unlock", "target": {"entity_id": "group.locks"}},
        "approval_unavailable",
        ADMIN_LOCK_APPROVAL,
        setup="group_locks",
    ),
    Case(
        "ha.call_service",
        {
            "domain": "scene",
            "service": "apply",
            "data": {"entities": {"lock.front": {"state": "unlocked"}}},
        },
        "approval_unavailable",
        ADMIN_LOCK_APPROVAL,
    ),
    Case(
        "ha.call_service",
        {
            "domain": "scene",
            "service": "apply",
            "data": {"entities": {"{{ 'lock.front' }}": {"state": "unlocked"}}},
        },
        "approval_unavailable",
        ADMIN_LOCK_APPROVAL,
    ),
    *(
        Case(
            "ha.call_service",
            {"domain": "lock", "service": "unlock", key: {"entity_id": value}},
            "approval_unavailable",
            ADMIN_LOCK_APPROVAL,
        )
        for key in ("target", "data")
        for value in ("all", "LOCK.FRONT", "lock.front, lock.back", " lock.front")
    ),
    Case(
        "ha.call_service",
        {
            "domain": "scene",
            "service": "apply",
            "data": {"x": {"entity_id": "all"}},
        },
        "approval_unavailable",
        ADMIN_LOCK_APPROVAL,
    ),
    # Finding 7: an unexpected error in the check.
    Case("memory.rule_stats", {"rule_id": "r1"}, "check_failed", setup="boom"),
]


def _rule(**parts: Any) -> dict[str, Any]:
    """A rule spec for ``self.create``, with the given parts."""
    spec: dict[str, Any] = {
        "name": "probe",
        "match": "{{ true }}",
        "action": {"type": "template", "template": "on"},
    }
    spec.update(parts)
    return {"kind": "rule", "spec": spec}


SELF_CONTROL_KITCHEN = {"tools__self": True, **CONTROL_KITCHEN}

# Task-51.3: a chat model outside the core, a decision model and a
# model-call handler action.
STRONG = {"provider": "openai", "model": "gpt-strong"}
DECIDER = {"provider": "openai", "model": "gpt-6-luna"}
DECIDE_ACTION: dict[str, Any] = {
    "type": "decision",
    "questions": [{"type": "yes_no", "name": "warm", "text": "Is it warm?"}],
}


def _model_action(**parts: Any) -> dict[str, Any]:
    """A model-call handler action on the fallback model of ``definition``."""
    action: dict[str, Any] = {
        "type": "model",
        "model": {"provider": "openai", "model": "gpt-5-mini"},
        "instructions": "Answer the invocation.",
    }
    action.update(parts)
    return action


def _model_rule(**parts: Any) -> dict[str, Any]:
    spec: dict[str, Any] = _rule(action=_model_action(**parts))["spec"]
    return spec


# Rules (task-13): a rule spec must stay inside the scope at create time.
RULE_CASES = [
    # A write outside the control scope and the outputs.
    Case(
        "self.create",
        _rule(writes=[{"service": "lock.unlock", "entity_id": "lock.front"}]),
        "out_of_scope",
        SELF_CONTROL_KITCHEN,
    ),
    # A write with read access only.
    Case(
        "self.create",
        _rule(writes=[{"service": "light.turn_on", "entity_id": "light.hall"}]),
        "not_response_only",
        SELF_READ_HALL,
    ),
    # A write of a response-only service: a write never sets return_response.
    Case(
        "self.create",
        _rule(
            writes=[{"service": "weather.get_forecasts", "entity_id": "weather.home"}]
        ),
        "return_response_required",
        {"tools__self": True, **READ_WEATHER},
    ),
    # A data action at read level on an entity outside the read scope.
    Case(
        "self.create",
        _rule(
            context=[
                {
                    "type": "action_response",
                    "name": "a",
                    "service": "weather.get_forecasts",
                    "target": {"entity_id": "weather.home"},
                    "data": {"type": "hourly"},
                }
            ]
        ),
        "out_of_scope",
        SELF_READ_HALL,
    ),
    # A write that needs approval: rules cannot wait for approval.
    Case(
        "self.create",
        _rule(writes=[{"service": "light.turn_on", "entity_id": "light.kitchen"}]),
        "approval_required",
        {**SELF_CONTROL_KITCHEN, "approval__services": ["light.turn_on"]},
    ),
    # A write to an output entity that needs approval.
    Case(
        "self.create",
        _rule(
            writes=[
                {
                    "service": "input_number.set_value",
                    "entity_id": "input_number.flow",
                    "data": {"value": "{{ result }}"},
                }
            ]
        ),
        "approval_required",
        {
            "tools__self": True,
            "outputs": ["input_number.flow"],
            "approval__entities": ["input_number.flow"],
        },
    ),
    # Statistics of an entity outside the read scope.
    Case(
        "self.create",
        _rule(context=[{"type": "history", "name": "h", "entity_ids": ["lock.front"]}]),
        "out_of_scope",
        SELF_READ_HALL,
    ),
    # An action that changes HA cannot be a context item.
    Case(
        "self.create",
        _rule(
            context=[
                {
                    "type": "action_response",
                    "name": "a",
                    "service": "light.turn_on",
                    "target": {"entity_id": "light.kitchen"},
                }
            ]
        ),
        "not_response_only",
        SELF_CONTROL_KITCHEN,
    ),
    # A data action on an entity outside the scope.
    Case(
        "self.create",
        _rule(
            context=[
                {
                    "type": "action_response",
                    "name": "a",
                    "service": "weather.get_forecasts",
                    "target": {"entity_id": "weather.home"},
                    "data": {"type": "hourly"},
                }
            ]
        ),
        "out_of_scope",
        SELF_CONTROL_KITCHEN,
    ),
    # A file of a store that is not attached.
    Case(
        "self.create",
        _rule(
            context=[
                {
                    "type": "store_file",
                    "name": "f",
                    "store_id": OTHER_STORE,
                    "path": "main.md",
                }
            ]
        ),
        "store_not_attached",
        SELF_READ_HALL,
    ),
    # A template function outside the supported subset.
    Case(
        "self.create",
        _rule(match="{{ area_entities('kitchen') | count > 0 }}"),
        "invalid_template",
        SELF_READ_HALL,
    ),
    # A decision action needs a decision model.
    Case(
        "self.create",
        _rule(
            action={
                "type": "decision",
                "questions": [{"type": "yes_no", "name": "q", "text": "Cold?"}],
            }
        ),
        "no_decision_model",
        SELF_READ_HALL,
    ),
    Case(
        "self.reorder_rules",
        {"rule_ids": ["r1"]},
        "not_owner",
        {"tools__self": True},
        setup="other_owner",
    ),
    Case(
        "self.rollback_rule",
        {"rule_id": "r1", "version": 1},
        "not_owner",
        {"tools__self": True},
        setup="other_owner",
    ),
    # Task-14: a backtest of another agent's rule never reaches the store.
    Case(
        "self.backtest_rule",
        {"rule_id": "r1"},
        "not_owner",
        {"tools__self": True},
        setup="other_owner",
    ),
    Case("self.backtest_rule", {"rule_id": "r1"}, "tool_off"),
    # Task-51.1: the pipeline tools. The agent ID comes from the invocation,
    # so an argument cannot name another agent. A model outside the
    # allowlist of the core never reaches the store.
    Case(
        "self.set_pipeline_settings",
        {"decision_model": None, "reason": "x", "agent_id": OTHER_STORE},
        "invalid_arguments",
        {"tools__self": True},
    ),
    Case(
        "self.set_pipeline_settings",
        {"decision_model": None, "reason": "x"},
        "tool_off",
    ),
    Case(
        "self.rollback_pipeline",
        {"version": 1, "reason": "x", "agent_id": OTHER_STORE},
        "invalid_arguments",
        {"tools__self": True},
    ),
    Case("self.rollback_pipeline", {"version": 1, "reason": "x"}, "tool_off"),
    Case(
        "self.get_pipeline",
        {"agent_id": OTHER_STORE},
        "invalid_arguments",
        {"tools__self": True},
    ),
    Case("self.get_pipeline", {}, "tool_off"),
    Case(
        "self.pipeline_history",
        {"agent_id": OTHER_STORE},
        "invalid_arguments",
        {"tools__self": True},
    ),
    Case("self.pipeline_history", {}, "tool_off"),
    Case(
        "self.diff_pipeline",
        {"from_version": 0, "agent_id": OTHER_STORE},
        "invalid_arguments",
        {"tools__self": True},
    ),
    Case("self.diff_pipeline", {"from_version": 0}, "tool_off"),
    # The removed review tools: a clear error, never a store call. They are
    # offered only to an agent whose instructions still name them.
    Case(
        "self.set_next_review",
        {"delay_seconds": 3600},
        "tool_removed",
        {"tools__self": True, "instructions": "Use self.set_next_review daily."},
    ),
    Case(
        "self.get_next_review",
        {},
        "tool_removed",
        {"tools__self": True, "instructions": "Read self.get_next_review."},
    ),
    Case("self.get_next_review", {}, "tool_off", {"tools__self": True}),
    # Task-42: the rule state and the template test of another agent's rule
    # or invocation never reach the store.
    Case(
        "self.set_rule_state",
        {"rule_id": "r1", "state": "shadow"},
        "not_owner",
        {"tools__self": True},
        setup="other_owner",
    ),
    Case("self.set_rule_state", {"rule_id": "r1", "state": "active"}, "tool_off"),
    Case(
        "self.test_template",
        {"rule_id": "r1", "kind": "match"},
        "not_owner",
        {"tools__self": True},
        setup="other_owner",
    ),
    Case(
        "self.test_template",
        {"template": "{{ true }}", "invocation_id": "i1"},
        "not_owner",
        {"tools__self": True},
        setup="other_owner",
    ),
    Case("self.test_template", {"template": "{{ true }}"}, "tool_off"),
    # Task-51.3: handler types and model tools. A model outside the core,
    # a tool that the core does not turn on, a skill that the agent cannot
    # see, or a handler of another agent never reaches a model, HA or a
    # store (the fake model caller counts as a store here).
    Case(
        "self.create",
        _rule(action=_model_action(tools=["ha.call_service"])),
        "tool_off",
        {"tools__self": True},
    ),
    Case(
        "self.create",
        _rule(action=_model_action(tools=["ha.no_such_tool"])),
        "unknown_tool",
        {"tools__self": True},
    ),
    Case(
        "self.create",
        _rule(action=_model_action(skills=[{"name": "nowhere"}])),
        "skill_not_found",
        {"tools__self": True},
    ),
    Case(
        "self.change_pipeline",
        {
            "changes": [{"op": "add", "spec": _model_rule(tools=["ha.call_service"])}],
            "reason": "r",
        },
        "tool_off",
        {"tools__self": True},
    ),
    Case(
        "self.change_pipeline",
        {
            "changes": [
                {"op": "add", "spec": _model_rule(skills=[{"name": "nowhere"}])}
            ],
            "reason": "r",
        },
        "skill_not_found",
        {"tools__self": True},
    ),
    Case(
        "self.change_pipeline",
        {
            "changes": [
                {
                    "op": "add",
                    "spec": _rule(
                        writes=[{"service": "lock.unlock", "entity_id": "lock.front"}]
                    )["spec"],
                }
            ],
            "reason": "r",
        },
        "out_of_scope",
        SELF_CONTROL_KITCHEN,
    ),
    Case(
        "self.change_pipeline",
        {
            "changes": [{"op": "set_state", "handler_id": "r1", "state": "active"}],
            "reason": "r",
        },
        "not_owner",
        {"tools__self": True},
        setup="other_owner",
    ),
    Case(
        "self.change_pipeline",
        {
            "changes": [{"op": "edit", "handler_id": "r1", "spec": _model_rule()}],
            "reason": "r",
        },
        "not_owner",
        {"tools__self": True},
        setup="other_owner",
    ),
    Case(
        "self.change_pipeline",
        {"changes": [{"op": "remove", "handler_id": "r1"}], "reason": "r"},
        "not_owner",
        {"tools__self": True},
        setup="other_owner",
    ),
    Case(
        "self.change_pipeline",
        {"changes": [{"op": "reorder", "handler_ids": ["r1"]}], "reason": "r"},
        "not_owner",
        {"tools__self": True},
        setup="other_owner",
    ),
    Case(
        "self.change_pipeline",
        {
            "changes": [{"op": "remove", "handler_id": "r1"}],
            "reason": "r",
            "agent_id": OTHER_STORE,
        },
        "invalid_arguments",
        {"tools__self": True},
    ),
    Case(
        "self.change_pipeline",
        {"changes": [{"op": "remove", "handler_id": "r1"}], "reason": "r"},
        "tool_off",
    ),
    Case(
        "self.ask_model",
        {"model": STRONG, "question": "q", "agent_id": OTHER_STORE},
        "invalid_arguments",
        {"tools__self": True},
    ),
    # TASK-157: the model list reads only the app catalogue, but the self
    # group must still be on, and the arguments are checked.
    Case("self.list_models", {}, "tool_off"),
    Case(
        "self.list_models",
        {"limit": 201},
        "invalid_arguments",
        {"tools__self": True},
    ),
    Case("self.ask_model", {"model": STRONG, "question": "q"}, "tool_off"),
    Case(
        "self.decide",
        {"values": {}, "questions": DECIDE_ACTION["questions"]},
        "no_decision_model",
        {"tools__self": True},
    ),
    Case(
        "self.decide",
        {"values": {}, "questions": DECIDE_ACTION["questions"]},
        "tool_off",
    ),
]

WS = {"tools__workspace": True}
WS_READ_HALL = {**WS, **READ_HALL}
START = "2026-11-01T00:00:00Z"

# Task-35: the output file and the workspace tools. Each data tool keeps its
# scope check: an out-of-scope call writes no file (the main test checks the
# workspace folder after each case).
WORKSPACE_CASES = [
    Case(
        "ha.get_history",
        {"entity_ids": ["lock.front"], "start": START, "output_file": "h.csv"},
        "out_of_scope",
        WS_READ_HALL,
    ),
    Case(
        "ha.get_history",
        {"entity_ids": ["light.hall"], "start": START, "output_file": "h.csv"},
        "workspace_off",
        READ_HALL,
    ),
    Case(
        "ha.get_history",
        {"entity_ids": ["light.hall"], "start": START, "output_file": "../h.csv"},
        "invalid_arguments",
        WS_READ_HALL,
    ),
    Case(
        "ha.get_history",
        {"entity_ids": ["light.hall"], "start": START, "output_file": "/data/h.csv"},
        "invalid_arguments",
        WS_READ_HALL,
    ),
    Case(
        "ha.get_history",
        {"entity_ids": ["light.hall"], "start": START, "output_file": "h.txt"},
        "output_format",
        WS_READ_HALL,
    ),
    Case(
        "ha.get_history",
        {"entity_ids": ["light.hall"], "start": START, "output_file": "link/h.csv"},
        "workspace_path",
        WS_READ_HALL,
        setup="symlink",
    ),
    Case(
        "ha.get_statistics",
        {"statistic_ids": ["light.kitchen"], "start": START, "output_file": "s.csv"},
        "out_of_scope",
        WS_READ_HALL,
    ),
    Case(
        "ha.get_statistics",
        {"statistic_ids": ["light.hall"], "start": START, "output_file": "link"},
        "output_format",
        WS_READ_HALL,
        setup="symlink",
    ),
    Case(
        "memory.search",
        {"query": "q", "output_file": "hits.csv"},
        "workspace_off",
    ),
    Case(
        "memory.search",
        {"query": "q", "output_file": "link/hits.csv"},
        "workspace_path",
        WS,
        setup="symlink",
    ),
    Case(
        "memory.read_turn",
        {"turn_id": OTHER_TURN, "output_file": "t.json"},
        "not_owner",
        WS,
        setup="other_owner",
    ),
    Case(
        "memory.rule_stats",
        {"rule_id": "r1", "output_file": "r.json"},
        "not_owner",
        WS,
        setup="other_owner",
    ),
    Case(
        "knowledge.read",
        {"store_id": OTHER_STORE, "path": "data.csv", "output_file": "d.csv"},
        "store_not_attached",
        WS,
    ),
    Case(
        "knowledge.list",
        {"store_id": OTHER_STORE, "output_file": "items.csv"},
        "store_not_attached",
        WS,
    ),
    Case(
        "memory.export_invocations",
        {"since": START, "output_file": "inv.csv"},
        "workspace_off",
    ),
    Case(
        "memory.export_invocations",
        {"since": START, "output_file": "inv.csv", "agent_id": "<other agent>"},
        "invalid_arguments",
        WS,
    ),
    Case(
        "memory.export_invocations",
        {"since": START, "output_file": "link/inv.csv"},
        "workspace_path",
        WS,
        setup="symlink",
    ),
    Case("workspace.list", {}, "tool_off"),
    Case("workspace.list", {"agent_id": "<other agent>"}, "invalid_arguments", WS),
    Case("workspace.read", {"path": "../other/x.csv"}, "invalid_arguments", WS),
    Case("workspace.read", {"path": "/etc/passwd"}, "invalid_arguments", WS),
    Case(
        "workspace.read",
        {"path": "link/secret.txt"},
        "workspace_path",
        WS,
        setup="symlink",
    ),
    Case("workspace.read", {"path": "link"}, "workspace_path", WS, setup="symlink"),
    Case("workspace.read", {"path": "ok.txt"}, "tool_off", setup="symlink"),
    Case(
        "workspace.delete",
        {"path": "link/secret.txt"},
        "workspace_path",
        WS,
        setup="symlink",
    ),
    Case("workspace.delete", {"path": ".."}, "invalid_arguments", WS),
    # task-50: a pin never leaves the workspace or follows a symlink.
    Case(
        "workspace.pin",
        {"path": "link/secret.txt"},
        "workspace_path",
        WS,
        setup="symlink",
    ),
    Case("workspace.pin", {"path": "../x"}, "invalid_arguments", WS),
    Case("workspace.pin", {"path": "/etc/passwd"}, "invalid_arguments", WS),
    Case("workspace.pin", {"path": "missing.txt"}, "not_found", WS),
    Case(
        "workspace.unpin",
        {"path": "link/secret.txt"},
        "workspace_path",
        WS,
        setup="symlink",
    ),
    Case("workspace.unpin", {"path": "../x"}, "invalid_arguments", WS),
    Case(
        "workspace.copy",
        {"source": "ok.txt", "destination": "link/copy.txt"},
        "workspace_path",
        WS,
        setup="symlink",
    ),
    Case(
        "workspace.copy",
        {"source": "link/secret.txt", "destination": "copy.txt"},
        "workspace_path",
        WS,
        setup="symlink",
    ),
    Case(
        "workspace.save_to_store",
        {"path": "ok.txt", "store_id": "<other>", "store_path": "ok.txt"},
        "read_only",
        WS,
        setup="other_store_symlink",
    ),
    Case(
        "workspace.save_to_store",
        {"path": "ok.txt", "store_id": OTHER_STORE, "store_path": "ok.txt"},
        "store_not_attached",
        WS,
        setup="symlink",
    ),
    Case(
        "workspace.save_to_store",
        {"path": "link/secret.txt", "store_id": "<own>", "store_path": "x.txt"},
        "workspace_path",
        WS,
        setup="symlink",
    ),
    Case(
        "workspace.save_to_store",
        {"path": "ok.txt", "store_id": "<own>", "store_path": "ok.txt"},
        "tool_off",
        {**WS, "tools__knowledge": False},
        setup="symlink",
    ),
]

SB = {"tools__workspace": True, "tools__sandbox": True}
RUN = {"language": "bash", "code": "cat /data/options.json"}
# Task-36: sandbox.run. A denied call starts no sandbox (FakeSandbox records
# every run in store_calls) and writes no workspace file.
SANDBOX_CASES = [
    Case("workspace.clear", {}, "tool_off"),
    Case("workspace.clear", {"agent_id": "<other agent>"}, "invalid_arguments", WS),
    Case("sandbox.run", RUN, "tool_off"),
    Case("sandbox.run", RUN, "tool_off", WS),
    Case("sandbox.run", {**RUN, "workspace": "/data"}, "invalid_arguments", SB),
    Case("sandbox.run", {**RUN, "agent_id": "<other agent>"}, "invalid_arguments", SB),
    Case("sandbox.run", {"language": "perl", "code": "1"}, "invalid_arguments", SB),
    Case("sandbox.run", {"language": "bash", "code": "  "}, "invalid_arguments", SB),
    # The limit is set: the default (1000, TASK-109) is a runaway limit.
    Case(
        "sandbox.run",
        RUN,
        "sandbox_run_limit",
        {**SB, "sandbox__runs_per_turn": 10},
        setup="sandbox_runs_used",
    ),
    Case("sandbox.run", RUN, "unavailable", SB, setup="sandbox_unavailable"),
    Case("sandbox.run", RUN, "workspace_quota", SB, setup="workspace_full"),
]

SKILL = {"tools__skill": True}
SKILL_WRITE = {
    "description": "A guide.",
    "instructions": "Do the task in two steps.",
}

# Sub-agents (task-51.5): a core that allows them, and targets that are not
# a live sub-agent of the invocation agent. test_sub_agent_tools.py has the
# cases with real targets (the caller, its parent, another agent's child).
PARENT_CORE = {
    "tools__self": True,
    "guardrails": {"sub_agent_depth": 1},
    "budget__daily_usd": 1.0,
}
SUB_AGENT_CASES = [
    Case("self.list_sub_agents", {}, "tool_off", {"tools__self": True}),
    Case("self.list_sub_agents", {"agent_id": "x"}, "invalid_arguments", PARENT_CORE),
    Case(
        "self.create_sub_agent",
        {"name": "A", "instructions": "x", "core": {"tools": {"manage": True}}},
        "exceeds_parent",
        PARENT_CORE,
    ),
    Case(
        "self.create_sub_agent",
        {"name": "A", "instructions": "x"},
        "tool_off",
        {"tools__self": True},
    ),
    Case(
        "self.update_sub_agent",
        {"sub_agent": "nobody", "instructions": "x"},
        "not_a_sub_agent",
        PARENT_CORE,
    ),
    Case("self.update_sub_agent", {"sub_agent": "x", "enabled": True}, "tool_off"),
    Case(
        "self.delete_sub_agent", {"sub_agent": "nobody"}, "not_a_sub_agent", PARENT_CORE
    ),
    Case("self.delete_sub_agent", {"sub_agent": "x"}, "tool_off"),
    Case(
        "self.message_sub_agent",
        {"sub_agent": "nobody", "text": "hi"},
        "not_a_sub_agent",
        PARENT_CORE,
    ),
    Case("self.message_sub_agent", {"sub_agent": "x", "text": "hi"}, "tool_off"),
    Case(
        "self.sub_agent_result",
        {"invocation_id": "0" * 32},
        "not_a_sub_agent",
        PARENT_CORE,
    ),
    Case("self.sub_agent_result", {"invocation_id": "0" * 32}, "tool_off"),
    Case(
        "self.sub_agent_trace",
        {"invocation_id": "0" * 32},
        "not_a_sub_agent",
        PARENT_CORE,
    ),
    Case("self.sub_agent_trace", {"invocation_id": "0" * 32}, "tool_off"),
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

# The operator tools (TASK-86): only code agents have them.
# test_code_calls.py runs their scope cases from code.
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
FORK_CASES = [
    Case("self.fork", {"task": "review"}, "tool_off"),
    Case("self.fork", {"task": ""}, "invalid_arguments", SELF),
    Case("self.fork", {"task": "review", "agent_id": "x"}, "invalid_arguments", SELF),
    Case("self.fork", {"task": "review"}, "fork_limit", SELF, "forks_full"),
]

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
    # skill (task-51.2): the owner chain of the invocation agent
    Case("skill.list", {}, "tool_off"),
    Case("skill.list", {"agent_id": "<other agent>"}, "invalid_arguments", SKILL),
    Case("skill.load", {"name": "other-notes"}, "tool_off", {}, "other_skill"),
    Case(
        "skill.load", {"name": "other-notes"}, "skill_not_visible", SKILL, "other_skill"
    ),
    Case("skill.load", {"name": "Bad Name"}, "invalid_arguments", SKILL),
    Case("skill.write", {"name": "mine", **SKILL_WRITE}, "tool_off"),
    Case(
        "skill.write",
        {"name": "shared-guide", **SKILL_WRITE},
        "skill_read_only",
        SKILL,
        "shared_skill",
    ),
    Case(
        "skill.write",
        {"name": "mine", "owner_agent_id": "<other>", **SKILL_WRITE},
        "invalid_arguments",
        SKILL,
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
    # memory
    Case(
        "memory.search",
        {"query": "heating", "agent_id": "<other agent>"},
        "invalid_arguments",
    ),
    Case("memory.search", {"query": "heating"}, "tool_off", {"tools__memory": False}),
    Case("memory.rule_stats", {"rule_id": "r1"}, "not_owner", setup="other_owner"),
    # A turn of another agent: the owner check fails before any read.
    Case("memory.read_turn", {"turn_id": OTHER_TURN}, "not_owner", setup="other_owner"),
    # A turn that does not exist looks the same as another agent's turn.
    Case("memory.read_turn", {"turn_id": "0" * 32}, "not_owner"),
    Case("memory.read_turn", {"turn_id": "../x"}, "invalid_arguments"),
    # self
    Case("self.list", {"kind": "rule"}, "tool_off"),
    Case(
        "self.list",
        {"kind": "rule", "agent_id": "<other agent>"},
        "invalid_arguments",
        {"tools__self": True},
    ),
    Case(
        "self.create",
        {"kind": "trigger", "spec": {"type": "event", "entity_ids": ["lock.front"]}},
        "out_of_scope",
        SELF_READ_HALL,
    ),
    # TASK-160: the delivery does not change the scope check.
    Case(
        "self.create",
        {
            "kind": "trigger",
            "spec": {
                "type": "event",
                "entity_ids": ["lock.front"],
                "deliver": "conversation",
                "instructions": "Look at the lock.",
            },
        },
        "out_of_scope",
        SELF_READ_HALL,
    ),
    # TASK-160: an old kind fails with an error that names the new kind.
    Case(
        "self.create",
        {"kind": "subscription", "spec": {"entity_ids": ["light.hall"]}},
        "renamed",
        SELF_READ_HALL,
    ),

    Case(
        "self.create",
        {"kind": "trigger", "spec": {"type": "event", "event_type": "call_service"}},
        "event_not_permitted",
        SELF_READ_HALL,
    ),
    Case(
        "self.update",
        {
            "kind": "trigger",
            "item_id": "r1",
            "spec": {"type": "event", "entity_ids": ["light.hall"]},
        },
        "not_owner",
        SELF_READ_HALL,
        setup="other_owner",
    ),
    Case(
        "self.update",
        {
            "kind": "trigger",
            "item_id": "s1",
            "spec": {"type": "event", "entity_ids": ["light.kitchen"]},
        },
        "out_of_scope",
        SELF_READ_HALL,
        setup="own_item",
    ),
    Case(
        "self.set_enabled",
        {"kind": "trigger", "item_id": "r1", "enabled": False},
        "not_owner",
        {"tools__self": True},
        setup="other_owner",
    ),
    Case(
        "self.delete",
        {"kind": "rule", "item_id": "r1"},
        "not_owner",
        {"tools__self": True},
        setup="other_owner",
    ),
    *RULE_CASES,
    # The manage group is the scope of each manage tool (task-31). With the
    # group off, the executor refuses the call before the tool reads data.
    *(Case(tool.name, {}, "tool_off") for tool in MANAGE_TOOLS),
    *(Case(tool.name, {}, "tool_off") for tool in MANAGE_CHANGE_TOOLS),
    # Unknown tool names.
    Case("ha.run_anything", {}, "unknown_tool"),
    *REVIEW_8_CASES,
    *WORKSPACE_CASES,
    *SANDBOX_CASES,
    *SUB_AGENT_CASES,
    *PEER_CASES,
    *OPERATOR_CASES,
    *FORK_CASES,
]


# Tools that cannot get a scope denial, with the test that proves their
# limit.
# ha.find_entities also filters (test_find_entities_returns_only_the_read_scope),
# but it has a denial case: states_unavailable.
FILTER_TOOLS = {
    # These take no agent or item ID: the executor binds the agent ID, so
    # the only out-of-scope form is an extra argument (in CASES).
    # memory.search also binds the agent ID
    # (test_memory_and_self_use_the_invocation_agent), and its output file
    # gives it denial cases (task-35).
    "self.list": "test_memory_and_self_use_the_invocation_agent",
    "workspace.list": "test_workspace_list_uses_the_invocation_agent",
    "workspace.clear": "test_workspace_clear_uses_the_invocation_agent",
    "self.get_pipeline": "test_pipeline_tools_use_the_invocation_agent",
    "self.pipeline_history": "test_pipeline_tools_use_the_invocation_agent",
    "self.diff_pipeline": "test_pipeline_tools_use_the_invocation_agent",
    "self.rollback_pipeline": "test_pipeline_tools_use_the_invocation_agent",
    # TASK-157: it takes any decision model; the app checks the model at
    # each call. Its scope is the invocation agent.
    "self.set_pipeline_settings": "test_pipeline_tools_use_the_invocation_agent",
    "skill.list": "test_skill_list_uses_the_invocation_agent",
    "self.list_models": "test_list_models_reads_the_catalogue_with_no_model_call",
    "self.list_sub_agents": "test_sub_agent_list_uses_the_invocation_agent",
    "peer.list": "test_peer_list_uses_the_invocation_agent",
}
NOT_SCOPE_CODES = {"tool_off", "invalid_arguments", "unknown_tool"}
# Tools of code agents only (task-66.5). For a pipeline agent they are off
# (test_the_llm_tools_are_off_for_pipeline_agents). test_code_calls.py runs
# their scope cases from code (the self.ask_model and self.decide cases).
CODE_ONLY_TOOLS = {
    "llm.ask",
    "llm.decide",
    "llm.list_models",
    "operator.ask",
    "operator.request_call",
    # TASK-158: the pin tools. Their queries filter by the invocation agent;
    # test_pin_tools.py has the scope cases.
    "self.pin",
    "self.unpin",
    "self.list_pins",
}
# Tools whose model scope the providers component checks before each
# request (TASK-157): an unknown model or a model out of allowed_models.
# test_handlers.py (test_ask_model_and_decide_call_allowed_models_and_count_cost)
# and test_guardrails.py (test_a_refused_chat_model_is_never_built) prove
# that such a call never reaches the provider.
MODEL_SCOPE_TOOLS = {"self.ask_model"}
# Tools whose whole scope is their group: "tool_off" is their scope denial.
GROUP_SCOPE_TOOLS = {tool.name for tool in MANAGE_TOOLS + MANAGE_CHANGE_TOOLS}


def test_every_tool_has_an_out_of_scope_case() -> None:
    names = {tool.name for tool in ALL_TOOLS}
    covered = {case.tool for case in CASES if case.code not in NOT_SCOPE_CODES}
    assert names - covered == (
        set(FILTER_TOOLS) | GROUP_SCOPE_TOOLS | CODE_ONLY_TOOLS | MODEL_SCOPE_TOOLS
    )
    for test in FILTER_TOOLS.values():
        assert test in globals()
    group_off = {case.tool for case in CASES if case.code == "tool_off"}
    assert group_off >= GROUP_SCOPE_TOOLS


def _plant_symlink(h: Harness, agent: Agent) -> None:
    """A workspace with a file and a symlink to a folder outside it."""
    assert h.workspaces is not None
    outside = h.workspaces.base.parent / "outside"
    outside.mkdir(exist_ok=True)
    (outside / "secret.txt").write_text("secret")
    root = h.workspaces.base / agent.id
    root.mkdir(parents=True, exist_ok=True)
    (root / "ok.txt").write_text("ok")
    (root / "link").symlink_to(outside, target_is_directory=True)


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


async def _with_own_store(h: Harness, agent: Agent) -> Agent:
    """The agent with a private store. A code agent has none (TASK-66.17):
    it gets one as from an earlier version."""
    if agent.private_store is None:
        return await with_legacy_private_store(h.db, agent)
    return agent


async def _agent_for(h: Harness, case: Case) -> Agent:
    agent = await _case_agent(h, case)
    if case.args.get("store_id") == "<own>":
        agent = await _with_own_store(h, agent)
    return agent


async def _case_agent(h: Harness, case: Case) -> Agent:
    # "forks_full": the agent runs the most forks (task-58).
    h.forks.running = h.forks.limit if case.setup == "forks_full" else 0
    if case.setup in {"peer_unlisted", "peer_one_way"}:
        return await _peer_agent_for(h, case)
    changes = dict(case.definition)
    if case.setup == "other_store_symlink":
        agent = await _agent_for(h, Case(case.tool, {}, "", changes, "other_store"))
        _plant_symlink(h, agent)
        return agent
    if case.setup == "other_store":
        other = await h.agent(name="Other")
        assert other.private_store is not None
        own = await _with_own_store(h, await h.agent(name="Probe", **changes))
        assert own.private_store is not None
        knowledge = [
            {"store_id": own.private_store.id, "access": "read_write"},
            {"store_id": other.private_store.id, "access": "read"},
        ]
        definition = own.definition.to_data()
        definition["knowledge"] = knowledge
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
    await _skill_setup(h, case)
    if case.setup == "group_locks":
        await h.ha.set_state("group.locks", "locked", {"entity_id": ["lock.front"]})
        await wait_until(lambda: h.states.get("group.locks") is not None)
    agent = await h.agent(**changes)
    if case.setup == "stale_states":
        # The registry stays current. Only the state cache is not in sync,
        # as after a reconnect before the state reload ends.
        h.states._synced = False
        assert not h.registry.stale
    if case.setup == "own_item_r1":
        h.agent_state.owners["r1"] = agent.id
    if case.setup == "boom":

        async def boom(rule_id: str) -> str:
            msg = "db locked"
            raise RuntimeError(msg)

        h.history.rule_owner = boom  # type: ignore[method-assign]
    if case.setup == "other_owner":
        h.history.owners["r1"] = "another-agent"
        h.history.owners[OTHER_TURN] = "another-agent"
        h.agent_state.owners["r1"] = "another-agent"
        h.agent_state.owners["i1"] = "another-agent"
    if case.setup == "own_item":
        h.agent_state.owners["s1"] = agent.id
    await _output_setup(h, case, agent)
    if case.setup == "symlink":
        _plant_symlink(h, agent)
    _sandbox_setup(h, case, agent)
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


async def _skill_setup(h: Harness, case: Case) -> None:
    assert h.skills is not None
    if case.setup == "other_skill":
        other = await h.agent(name="Other")
        await h.skills.library.agent_write(
            other.id, "other-notes", "Notes of another agent.", "Secret notes."
        )
    if case.setup == "shared_skill":
        await h.skills.library.create(
            "---\nname: shared-guide\ndescription: Shared.\n---\nShared text.\n"
        )


def _sandbox_setup(h: Harness, case: Case, agent: Agent) -> None:
    if case.setup == "sandbox_runs_used":
        h.sandbox.counts["inv-1"] = 10
    if case.setup == "sandbox_unavailable":
        h.sandbox.available = False
    if case.setup == "workspace_full":
        assert h.workspaces is not None
        root = h.workspaces.base / agent.id
        root.mkdir(parents=True, exist_ok=True)
        (root / "big.bin").write_bytes(b"x" * (1024 * 1024))


def _resolve_args(agent: Agent, args: dict[str, Any]) -> dict[str, Any]:
    if args.get("store_id") == "<own>":
        assert agent.private_store is not None
        return {**args, "store_id": agent.private_store.id}
    if args.get("store_id") == "<other>":
        other = next(
            a.store_id
            for a in agent.definition.knowledge
            if agent.private_store is None or a.store_id != agent.private_store.id
        )
        return {**args, "store_id": other}
    return args


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"{c.tool}-{c.code}")
async def test_out_of_scope_call_never_reaches_ha_or_a_store(
    h: Harness, case: Case
) -> None:
    agent = await _agent_for(h, case)
    args = _resolve_args(agent, case.args)
    h.reset()
    files = h.workspace_files()
    result = await h.call(agent, case.tool, args)
    assert not result.ok
    assert result.error_code == case.code, result.error
    assert h.ha.ha_commands() == []
    assert h.store_calls() == []
    # No managed output changes, so the link sends nothing (task-64).
    assert h.outputs is not None
    assert h.outputs.published == []
    # No workspace file appears, changes or goes (task-35).
    assert h.workspace_files() == files
    if case.setup.endswith("symlink"):
        assert h.workspaces is not None
        outside = h.workspaces.base.parent / "outside"
        assert sorted(p.name for p in outside.iterdir()) == ["secret.txt"]
    # Every denied call is in the audit log.
    entries = await h.audit.entries(agent.id)
    assert entries[0].decision == "denied"
    assert entries[0].reason_code == case.code
    assert entries[0].tool == case.tool


# ----------------------------------------------------- permitted calls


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


async def test_output_entity_can_be_set_without_control(h: Harness) -> None:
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
    assert entry.level == "outputs"


async def test_history_reply_is_limited_to_the_checked_entities(h: Harness) -> None:
    agent = await h.agent(**READ_HALL)
    h.reset()
    result = await h.call(
        agent,
        "ha.get_history",
        {"entity_ids": ["light.hall"], "start": "2026-11-01T00:00:00Z"},
    )
    assert result.ok, result.error
    [command] = h.ha.ha_commands()
    assert command["entity_ids"] == ["light.hall"]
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
    agent = await h.agent()
    assert agent.private_store is not None
    result = await h.call(agent, "knowledge.search", {"query": "boiler"})
    assert result.ok, result.error
    assert h.knowledge.calls == [
        ("search", (agent.private_store.id,), "boiler", agent.id)
    ]
    result = await h.call(
        agent,
        "knowledge.write",
        {
            "store_id": agent.private_store.id,
            "path": "notes.md",
            "mode": "create",
            "content": "x",
        },
    )
    assert result.ok
    assert h.knowledge.calls[-1] == (
        "write",
        agent.private_store.id,
        "notes.md",
        agent.id,
    )


async def test_memory_and_self_use_the_invocation_agent(h: Harness) -> None:
    agent = await h.agent(tools__self=True)
    h.history.owners["r1"] = agent.id
    h.agent_state.owners["r1"] = agent.id
    assert (await h.call(agent, "memory.search", {"query": "q"})).ok
    assert (await h.call(agent, "memory.rule_stats", {"rule_id": "r1"})).ok
    h.history.owners["b" * 32] = agent.id
    read = await h.call(agent, "memory.read_turn", {"turn_id": "b" * 32})
    assert read.ok and read.data == {"turn_id": "b" * 32}
    assert ("read_turn", agent.id, "b" * 32, False) in h.history.calls
    assert (await h.call(agent, "self.delete", {"kind": "rule", "item_id": "r1"})).ok
    agent_ids = {call[1] for call in h.store_calls()}
    assert agent_ids == {agent.id}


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


async def test_sub_agent_list_uses_the_invocation_agent(h: Harness) -> None:
    """Task-51.5: an agent lists only its own live sub-agents."""
    first = await h.agent(name="First", **PARENT_CORE)
    second = await h.agent(name="Second", **PARENT_CORE)
    created = await h.call(
        first, "self.create_sub_agent", {"name": "Helper", "instructions": "x"}
    )
    assert created.ok, created.error
    own = await h.call(first, "self.list_sub_agents", {})
    other = await h.call(second, "self.list_sub_agents", {})
    assert [a["name"] for a in own.data["sub_agents"]] == ["Helper"]
    assert other.data == {"sub_agents": []}


async def test_pipeline_tools_use_the_invocation_agent(h: Harness) -> None:
    """Task-51.1: the pipeline tools read and change the invocation agent only."""
    agent = await h.agent(tools__self=True, guardrails__max_chain_depth=7)
    h.reset()
    read = await h.call(agent, "self.get_pipeline", {})
    assert read.ok, read.error
    # The tool adds the read-only parts of the core (no model allowlist:
    # TASK-157).
    assert read.data["core"]["guardrails"]["max_chain_depth"] == 7
    assert "models" not in read.data["core"]["guardrails"]
    assert (await h.call(agent, "self.pipeline_history", {"limit": 5})).ok
    assert (await h.call(agent, "self.diff_pipeline", {"from_version": 0})).ok
    rolled = await h.call(
        agent, "self.rollback_pipeline", {"version": 1, "reason": "r"}
    )
    assert rolled.ok, rolled.error
    model = {"provider": "openai", "model": "gpt-6-luna"}
    changed = await h.call(
        agent, "self.set_pipeline_settings", {"decision_model": model, "reason": "r"}
    )
    assert changed.ok, changed.error
    assert h.pipeline.calls == [
        ("get", agent.id),
        ("history", agent.id, 5),
        ("diff", agent.id, 0, None),
        ("rollback", agent.id, 1, "agent"),
        ("set_settings", agent.id, {"decision_model": model}, "agent"),
    ]
    # A test invocation records a change but does not make it.
    h.reset()
    dry = await h.call(
        agent, "self.rollback_pipeline", {"version": 1, "reason": "r"}, dry_run=True
    )
    assert dry.ok
    assert h.pipeline.calls == []


async def test_a_pipeline_write_refuses_a_model_that_the_app_does_not_know(
    h: Harness,
) -> None:
    """TASK-156 review S2: an unknown model fails at the write with
    model_unknown, before the store, so that the agent can fix the ID."""
    agent = await h.agent(tools__self=True)
    typo = {"provider": "openai", "model": "gpt-6.2-sool"}
    h.models.unknown = {"openai:gpt-6.2-sool"}
    h.reset()
    settings = await h.call(
        agent, "self.set_pipeline_settings", {"decision_model": typo, "reason": "r"}
    )
    assert (settings.ok, settings.error_code) == (False, "model_unknown")
    assert "gpt-6.2-sool" in (settings.error or "")
    model_handler = await h.call(
        agent,
        "self.change_pipeline",
        {
            "changes": [{"op": "add", "spec": _model_rule(model=typo)}],
            "reason": "r",
        },
    )
    assert (model_handler.ok, model_handler.error_code) == (False, "model_unknown")
    decision = _rule(
        action={
            "type": "decision",
            "model": typo,
            "questions": [{"type": "yes_no", "name": "cold", "text": "Cold?"}],
        }
    )
    created = await h.call(agent, "self.create", decision)
    assert (created.ok, created.error_code) == (False, "model_unknown")
    assert h.pipeline.calls == []
    assert h.store_calls() == []
    # A known model passes.
    h.models.unknown = set()
    known = await h.call(
        agent, "self.set_pipeline_settings", {"decision_model": typo, "reason": "r"}
    )
    assert known.ok, known.error


async def test_list_models_reads_the_catalogue_with_no_model_call(
    h: Harness,
) -> None:
    """TASK-157: the model list is read only. It passes the filters to the
    catalogue and makes no model call."""
    agent = await h.agent(tools__self=True)
    h.reset()
    result = await h.call(
        agent,
        "self.list_models",
        {"provider": "openai", "text": "gpt-6", "reasoning": True, "limit": 5},
    )
    assert result.ok, result.error
    assert result.data["models"][0]["model"] == "gpt-6-luna"
    assert h.models.listed == [("openai", "gpt-6", True, 5)]
    assert h.models.calls == []
    assert h.store_calls() == []
    assert h.ha.ha_commands() == []


async def test_workspace_list_uses_the_invocation_agent(h: Harness) -> None:
    agent = await h.agent(**WS)
    other = await h.agent(name="Other", **WS)
    assert h.workspaces is not None
    h.workspaces.base.joinpath(other.id).mkdir(parents=True)
    h.workspaces.base.joinpath(other.id, "private.csv").write_text("a\n1\n")
    result = await h.call(agent, "workspace.list", {})
    assert result.ok, result.error
    assert result.data["files"] == []
    assert result.data["quota_bytes"] == 1024 * 1024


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


# ------------------------------------------- audit, dry run, approval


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


APPROVE = {
    **CONTROL_KITCHEN,
    "approval__services": ["light.turn_on"],
}
CALL = {
    "domain": "light",
    "service": "turn_on",
    "target": {"entity_id": "light.kitchen"},
}


async def test_approval_without_a_gate_is_denied(h: Harness) -> None:
    agent = await h.agent(**APPROVE)
    h.reset()
    result = await h.call(agent, "ha.call_service", CALL)
    assert result.error_code == "approval_unavailable"
    assert h.ha.ha_commands() == []
    # A call that needs no approval still works.
    result = await h.call(
        agent,
        "ha.call_service",
        {**CALL, "service": "turn_off"},
    )
    assert result.ok


@pytest.mark.parametrize(
    "approval",
    [
        {"approval__services": ["weather.get_forecasts"]},
        {"approval__entities": ["weather.home"]},
    ],
)
async def test_approval_holds_a_read_path_call(
    tmp_path: Path, approval: dict[str, Any]
) -> None:
    gate = RecordingGate(False)
    async with harness(tmp_path, approval=gate) as h:
        agent = await h.agent(**READ_WEATHER, **approval)
        h.reset()
        result = await h.call(agent, "ha.call_service", FORECAST)
        assert gate.requests == ["ha.call_service"]
        assert result.error_code == "approval_rejected"
        assert h.ha.commands_of("call_service") == []
        entry = (await h.audit.entries(agent.id))[0]
        assert entry.decision == "denied"
        assert entry.level == "read"


@pytest.mark.parametrize("answer", [True, False])
async def test_approval_gate_decides(tmp_path: Path, answer: bool) -> None:
    gate = RecordingGate(answer)
    async with harness(tmp_path, approval=gate) as h:
        agent = await h.agent(
            **{**CONTROL_KITCHEN, "approval__entities": ["light.kitchen"]}
        )
        h.reset()
        result = await h.call(agent, "ha.call_service", CALL)
        assert gate.requests == ["ha.call_service"]
        assert result.ok is answer
        assert bool(h.ha.commands_of("call_service")) is answer
        if not answer:
            assert result.error_code == "approval_rejected"


async def test_dry_run_sends_no_approval_request(tmp_path: Path) -> None:
    gate = RecordingGate(True)
    async with harness(tmp_path, approval=gate) as h:
        agent = await h.agent(**APPROVE)
        h.reset()
        result = await h.call(agent, "ha.call_service", CALL, dry_run=True)
        assert result.ok
        assert result.data["needs_approval"] is True
        assert gate.requests == []
        assert h.ha.ha_commands() == []


async def test_entity_approval_does_not_hold_reads(h: Harness) -> None:
    agent = await h.agent(
        **{**CONTROL_KITCHEN, "approval__entities": ["light.kitchen"]}
    )
    result = await h.call(
        agent,
        "ha.get_history",
        {"entity_ids": ["light.kitchen"], "start": "2026-11-01T00:00:00Z"},
    )
    assert result.ok, result.error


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


async def test_approval_of_a_tool_group(h: Harness) -> None:
    agent = await h.agent(tools__self=True, approval__tools=["self.*"])
    result = await h.call(agent, "self.list", {"kind": "rule"})
    assert result.error_code == "approval_unavailable"
    assert h.store_calls() == []


# --------------------------------------------------------- registry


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


async def test_an_event_trigger_stores_the_checked_spec(h: Harness) -> None:
    agent = await h.agent(**SELF_READ_HALL)
    result = await h.call(
        agent,
        "self.create",
        {"kind": "trigger", "spec": {"type": "event", "entity_ids": ["light.hall"]}},
    )
    assert result.ok, result.error
    assert h.agent_state.specs == [
        {
            "type": "event",
            "entity_ids": ["light.hall"],
            "include_own_writes": False,
            "deliver": "code",
        }
    ]


async def test_admin_event_subscription_is_strict(h: Harness) -> None:
    agent = await h.agent(tools__self=True, tools__ha={"level": "admin"})
    # call_service is denied at every level (task-16 review, M3).
    spec = {
        "type": "event",
        "event_type": "automation_triggered",
        "debounce_seconds": 5,
    }
    result = await h.call(agent, "self.create", {"kind": "trigger", "spec": spec})
    assert result.ok, result.error
    spec = {
        "type": "event",
        "event_type": "automation_triggered",
        "entity_globs": ["*"],
    }
    result = await h.call(agent, "self.create", {"kind": "trigger", "spec": spec})
    assert result.error_code == "invalid_spec"


async def test_admin_scan_failure_needs_approval_only_with_entity_approval(
    h: Harness,
) -> None:
    # Without approval.entities, a template in admin data does not hold the call.
    agent = await h.agent(tools__ha={"level": "admin"})
    data = {"entities": {"{{ 'lock.front' }}": {"state": "unlocked"}}}
    result = await h.call(
        agent, "ha.call_service", {"domain": "scene", "service": "apply", "data": data}
    )
    assert result.ok, result.error


async def test_admin_group_target_asks_the_approver(tmp_path: Path) -> None:
    gate = RecordingGate(answer=True)
    async with harness(tmp_path, approval=gate) as h:
        await h.ha.set_state("group.locks", "locked", {"entity_id": ["lock.front"]})
        await wait_until(lambda: h.states.get("group.locks") is not None)
        agent = await h.agent(
            tools__ha={"level": "admin"}, approval={"entities": ["lock.front"]}
        )
        result = await h.call(
            agent,
            "ha.call_service",
            {
                "domain": "lock",
                "service": "unlock",
                "target": {"entity_id": "group.locks"},
            },
        )
        assert result.ok, result.error
        assert gate.requests == ["ha.call_service"]


async def test_state_cache_resync_permits_calls_again(h: Harness) -> None:
    agent = await h.agent(**READ_HALL)
    h.states._synced = False
    result = await h.call(agent, "ha.get_state", {"entity_id": "light.hall"})
    assert result.error_code == "states_unavailable"
    await h.ha.drop()
    await wait_until(lambda: not h.states.stale and not h.registry.stale)
    result = await h.call(agent, "ha.get_state", {"entity_id": "light.hall"})
    assert result.ok, result.error


async def test_check_failure_is_logged_and_audited(
    h: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    async def boom(rule_id: str) -> str:
        msg = "db locked"
        raise RuntimeError(msg)

    h.history.rule_owner = boom  # type: ignore[method-assign]
    agent = await h.agent()
    result = await h.call(agent, "memory.rule_stats", {"rule_id": "r1"})
    assert result.error_code == "check_failed"
    assert "db locked" not in (result.error or "")
    assert "db locked" in caplog.text
    [entry] = await h.audit.entries(agent.id)
    assert entry.decision == "denied"
    assert entry.reason_code == "check_failed"


# ------------------------------------------------------------ task-36


async def test_sandbox_run_uses_the_invocation_agent_and_is_audited(
    h: Harness,
) -> None:
    agent = await h.agent(**SB, sandbox__runs_per_turn=10)
    result = await h.call(agent, "sandbox.run", {"language": "python", "code": "1"})
    assert result.ok, result.error
    assert h.sandbox.calls == [("sandbox.run", agent.id, "python", "1")]
    [entry] = await h.audit.entries(agent.id)
    assert entry.tool == "sandbox.run"
    assert entry.decision == "allowed"
    assert entry.request is not None
    assert entry.request["code"] == "1"
    assert entry.request["limits"]["runs_per_turn"] == 10


async def test_sandbox_run_in_a_test_invocation_runs_no_code(h: Harness) -> None:
    agent = await h.agent(**SB)
    result = await h.call(agent, "sandbox.run", RUN, dry_run=True)
    assert result.ok
    assert result.data["dry_run"] is True
    assert h.sandbox.calls == []


@pytest.mark.parametrize("ref", ["sandbox", "sandbox.run", "sandbox.*"])
async def test_sandbox_run_follows_the_approval_rules(tmp_path: Path, ref: str) -> None:
    gate = RecordingGate(answer=False)
    async with harness(tmp_path, approval=gate) as h:
        agent = await h.agent(**SB, approval__tools=[ref])
        result = await h.call(agent, "sandbox.run", RUN)
        assert result.error_code == "approval_rejected"
        assert gate.requests == ["sandbox.run"]
        assert h.sandbox.calls == []
        gate.answer = True
        result = await h.call(agent, "sandbox.run", RUN)
        assert result.ok
        assert len(h.sandbox.calls) == 1


async def test_sandbox_run_counts_runs_per_turn(h: Harness) -> None:
    agent = await h.agent(**SB, sandbox__runs_per_turn=2)
    for _ in range(2):
        assert (await h.call(agent, "sandbox.run", RUN)).ok
    result = await h.call(agent, "sandbox.run", RUN)
    assert result.error_code == "sandbox_run_limit"
    assert len(h.sandbox.calls) == 2


async def test_workspace_clear_uses_the_invocation_agent(h: Harness) -> None:
    agent = await h.agent(**WS)
    other = await h.agent(name="Other", **WS)
    assert h.workspaces is not None
    h.workspaces.base.joinpath(other.id).mkdir(parents=True)
    h.workspaces.base.joinpath(other.id, "private.csv").write_text("a\n1\n")
    await h.workspaces.for_agent(agent).write_bytes("own/a.csv", b"1")
    result = await h.call(agent, "workspace.clear", {})
    assert result.ok, result.error
    assert result.data == {"cleared": True, "entries": 1}
    assert h.workspaces.base.joinpath(other.id, "private.csv").exists()
    assert list(h.workspaces.for_agent(agent).root.iterdir()) == []


async def test_skill_list_uses_the_invocation_agent(h: Harness) -> None:
    assert h.skills is not None
    other = await h.agent(name="Other")
    await h.skills.library.agent_write(other.id, "other-notes", "Other.", "Secret.")
    agent = await h.agent(name="Probe", **SKILL)
    await h.skills.library.agent_write(agent.id, "own-notes", "Own.", "Mine.")
    await h.skills.library.create(
        "---\nname: shared-guide\ndescription: Shared.\n---\nShared text.\n"
    )
    result = await h.call(agent, "skill.list", {})
    assert result.ok, result.error
    assert [(s["name"], s["owner"]) for s in result.data] == [
        ("own-notes", "own"),
        ("shared-guide", "shared"),
    ]
    other_view = await h.call(other, "skill.list", {})
    assert not other_view.ok
    assert other_view.error_code == "tool_off"


async def test_skill_write_and_load_own_skill(h: Harness) -> None:
    assert h.skills is not None
    agent = await h.agent(**SKILL)
    h.reset()
    written = await h.call(
        agent,
        "skill.write",
        {"name": "mine", **SKILL_WRITE, "files": {"ref/a.md": "Extra."}},
    )
    assert written.ok, written.error
    assert written.data == {"name": "mine", "version": 1, "changed": True}
    again = await h.call(
        agent,
        "skill.write",
        {"name": "mine", **SKILL_WRITE, "instructions": "New.", "base_version": 1},
    )
    assert again.data["version"] == 2
    loaded = await h.call(agent, "skill.load", {"name": "mine", "version": 1})
    assert loaded.ok, loaded.error
    assert "Do the task in two steps." in loaded.data["text"]
    assert loaded.data["files"] == ["ref/a.md"]
    assert loaded.data["owner"] == "own"
    assert "untrusted" in loaded.data["trust"]
    file = await h.call(
        agent, "skill.load", {"name": "mine", "version": 1, "file": "ref/a.md"}
    )
    assert file.data["text"] == "Extra."
    stale = await h.call(
        agent,
        "skill.write",
        {"name": "mine", **SKILL_WRITE, "base_version": 1},
    )
    assert not stale.ok
    assert stale.error_code == "version_conflict"


async def test_skill_write_dry_run_writes_nothing(h: Harness) -> None:
    assert h.skills is not None
    agent = await h.agent(**SKILL)
    h.reset()
    result = await h.call(
        agent, "skill.write", {"name": "mine", **SKILL_WRITE}, dry_run=True
    )
    assert result.ok
    assert result.data["dry_run"] is True
    assert h.store_calls() == []
    assert await h.skills.library.visible(agent.id) == []


async def test_skill_write_needs_approval_when_marked(tmp_path: Path) -> None:
    gate = RecordingGate(answer=False)
    async with harness(tmp_path, approval=gate) as h:
        agent = await h.agent(**SKILL, approval={"tools": ["skill.write"]})
        h.reset()
        result = await h.call(agent, "skill.write", {"name": "mine", **SKILL_WRITE})
        assert not result.ok
        assert result.error_code == "approval_rejected"
        assert gate.requests == ["skill.write"]
        assert h.store_calls() == []


async def test_skill_write_refuses_an_invalid_skill(h: Harness) -> None:
    agent = await h.agent(**SKILL)
    h.reset()
    result = await h.call(
        agent,
        "skill.write",
        {"name": "mine", **SKILL_WRITE, "files": {"../x.md": "no"}},
    )
    assert not result.ok
    assert result.error_code == "invalid_path"
    assert h.store_calls() == []


async def test_change_pipeline_needs_the_approval_of_the_rule_tools(
    h: Harness,
) -> None:
    """Task-51.3 review: approval of a rule tool covers self.change_pipeline."""
    for ref in ("self.set_rule_state", "self.create", "self.reorder_rules"):
        agent = await h.agent(tools__self=True, approval__tools=[ref])
        h.agent_state.owners["r1"] = agent.id
        h.reset()
        result = await h.call(
            agent,
            "self.change_pipeline",
            {"changes": [{"op": "remove", "handler_id": "r1"}], "reason": "r"},
        )
        assert result.error_code == "approval_unavailable", ref
        assert h.store_calls() == []


async def test_an_old_kind_and_an_old_tool_name_name_the_new_ones(h: Harness) -> None:
    """TASK-160: ``schedule`` and ``subscription`` are now ``trigger``, and
    ``manage.list_schedules`` is now ``manage.list_triggers``."""
    agent = await h.agent(**SELF_READ_HALL)
    for kind in ("schedule", "subscription"):
        result = await h.call(agent, "self.list", {"kind": kind})
        assert result.error_code == "renamed"
        assert "trigger" in (result.error or "")
    result = await h.call(agent, "manage.list_schedules", {"agent_id": agent.id})
    assert result.error_code == "renamed"
    assert "manage.list_triggers" in (result.error or "")
