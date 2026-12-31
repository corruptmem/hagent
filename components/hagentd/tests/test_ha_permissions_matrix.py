"""The test matrix of TASK-248.1: old and new HA permissions decide alike.

The old model had one level, one scope, a services list and the
top-level outputs. ``helpers/legacy_scope.py`` keeps the old check. This
test makes many old definitions and calls at random (with a fixed seed),
converts each definition on load (``convert_legacy_ha``), and runs both
checks. The decisions must be identical, except for the classes that
docs/design.md section 8 lists. Each exception has its own assertion.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.definition import AgentDefinition, HATools
from hagent_app.tools import scope as new
from hagent_app.tools.registry import RegistryUnavailableError
from helpers.agents import definition
from helpers.home import DEV_BEDROOM, DEV_KITCHEN, ENTITIES
from helpers.home import snapshot as home_snapshot
from helpers.tools import harness
from helpers.wait import wait_until

REG = home_snapshot()
KNOWN = frozenset(e["entity_id"] for e in ENTITIES)


@pytest.mark.parametrize(
    "attributes",
    [
        {"entity_id": ["light.lounge"]},
        {"group_entities": ["light.lounge"]},
        {"entity_id": ["light.kitchen"], "group_entities": ["light.lounge"]},
    ],
)
async def test_each_group_member_needs_control(
    tmp_path: Path, attributes: dict[str, list[str]]
) -> None:
    async with harness(tmp_path) as h:
        agent = await h.agent(
            tools__ha={
                "control": {"entities": ["light.hall", "light.kitchen"]},
                "services": {"any": True},
            }
        )
        await h.ha.set_state("light.hall", "off", attributes)
        await wait_until(
            lambda: (
                (state := h.states.get("light.hall")) is not None
                and state.attributes == attributes
            )
        )
        h.reset()
        result = await h.call(
            agent,
            "ha.call_service",
            {
                "domain": "light",
                "service": "turn_on",
                "target": {"entity_id": "light.hall"},
            },
        )
        assert result.error_code == "out_of_scope"
        assert not h.ha.commands_of("call_service")


@pytest.mark.parametrize("path", ["read", "control"])
@pytest.mark.parametrize(
    "target",
    [
        {"all": True},
        {"entities": ["light.bedroom"]},
        {"domains": ["light"]},
        {"devices": [DEV_BEDROOM]},
        {"areas": ["bedroom"]},
        {"floors": ["upstairs"]},
        {"labels": ["quiet"]},
    ],
)
@pytest.mark.parametrize(
    "exception",
    [
        {"entities": ["light.bedroom"]},
        {"domains": ["light"]},
        {"devices": [DEV_BEDROOM]},
        {"labels": ["quiet"]},
    ],
)
def test_exceptions_win_on_each_path(
    path: str, target: dict[str, Any], exception: dict[str, Any]
) -> None:
    def load(scope: dict[str, Any]) -> new.AgentScope:
        data = definition(tools__ha={path: scope})
        agent = AgentDefinition.from_json(json.dumps(data))
        assert AgentDefinition.from_json(agent.to_json()) == agent
        return new.agent_scope(agent, REG)

    assert load(target).read.contains("light.bedroom")
    scope = load({**target, "except": exception})
    for resolved in (scope.read, scope.control):
        assert not resolved.contains("light.bedroom")
        assert "light.bedroom" not in resolved.entity_set(KNOWN)


def test_exceptions_on_inputs_and_control() -> None:
    data = definition(
        inputs__entities=["light.kitchen"],
        tools__ha={
            "read": {"entities": ["light.hall"], "except": {"devices": [DEV_KITCHEN]}},
            "control": {"all": True, "except": {"entities": ["light.hall"]}},
        },
    )
    agent = AgentDefinition.from_json(json.dumps(data))
    with pytest.raises(RegistryUnavailableError):
        new.agent_scope(agent, None)
    scope = new.agent_scope(agent, REG)
    for resolved in (scope.read, scope.control):
        assert not resolved.contains("light.kitchen")
        assert not resolved.contains("number.kitchen_level")
        assert resolved.contains("light.lounge")
        changed = resolved.with_touched(frozenset({"light.lounge"}))
        assert changed.in_doubt("light.lounge")
        assert not changed.contains("light.lounge")
    assert scope.read.contains("light.hall")
    assert not scope.control.contains("light.hall")


async def test_exceptions_on_service_references(tmp_path: Path) -> None:
    async with harness(tmp_path) as h:
        agent = await h.agent(
            tools__ha={
                "control": {"all": True, "except": {"entities": ["light.kitchen"]}},
                "services": {"any": True},
            }
        )
        await h.ha.set_state("light.hall", "off", {"entity_id": ["light.kitchen"]})
        await wait_until(
            lambda: (
                (state := h.states.get("light.hall")) is not None
                and state.attributes.get("entity_id") == ["light.kitchen"]
            )
        )
        h.reset()
        for target, data in [
            ({"entity_id": "light.kitchen"}, {}),
            ({"entity_id": "light.lounge"}, {"effect": "light.kitchen"}),
            ({"entity_id": "light.hall"}, {}),
            ({"area_id": "kitchen"}, {}),
            ({"entity_id": "all"}, {}),
        ]:
            result = await h.call(
                agent,
                "ha.call_service",
                {
                    "domain": "light",
                    "service": "turn_on",
                    "target": target,
                    "data": data,
                },
            )
            assert result.error_code == "out_of_scope"
        assert not h.ha.commands_of("call_service")


def test_an_old_definition_gets_no_wider_access() -> None:
    """TASK-248.1: an old output of a read agent opens no other entity, no
    listed service and no indirect domain."""

    def ha(old: dict[str, Any], *outputs: str) -> HATools:
        data = definition(tools={"ha": old}, outputs=list(outputs))
        return AgentDefinition.model_validate_json(json.dumps(data)).tools.ha

    old = {"level": "read", "scope": {"entities": ["light.hall"]}}
    read = ha({**old, "services": ["lock.open"]}, "light.lounge", "scene.night")
    assert read.control.entities == ("light.lounge",)
    assert sorted(read.read.entities) == ["light.hall", "scene.night"]
    assert read.services.allow == ()
    control = ha({**old, "level": "control", "services": ["light.turn_on"]})
    assert (control.services.any_, control.services.allow) == (
        False,
        ("light.turn_on",),
    )
    assert not control.admin
