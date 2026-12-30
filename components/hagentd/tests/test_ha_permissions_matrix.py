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
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.bounds import bound_errors, inherit_limits
from hagent_app.agents.definition import INDIRECT_DOMAINS, AgentDefinition
from hagent_app.tools import scope as new
from hagent_app.tools.registry import RegistryUnavailableError
from helpers import legacy_scope as old
from helpers.agents import definition
from helpers.home import DEV_BEDROOM, DEV_KITCHEN, DEV_THERMO, ENTITIES, SERVICES
from helpers.home import snapshot as home_snapshot
from helpers.tools import harness
from helpers.wait import wait_until

REG = home_snapshot()
KNOWN = frozenset(e["entity_id"] for e in ENTITIES)
ENTITY_IDS = sorted(KNOWN)
DOMAINS = sorted({e.split(".", 1)[0] for e in ENTITY_IDS} | {"switch", "group"})
SERVICE_NAMES = sorted(f"{d}.{s}" for d, found in SERVICES.items() for s in found)
GROUPS = {"light.hall": ("light.bedroom",), "light.lounge": ("light.hall",)}
CONTROL_SERVICES = [
    "light.turn_on",
    "light.*",
    "switch.turn_on",
    "switch.*",
    "script.turn_on",
    "script.morning",
    "mqtt.publish",
    "weather.get_forecasts",
    "media_player.join",
    "scene.apply",
    "climate.set_temperature",
    "input_boolean.*",
    "homeassistant.turn_on",
    "persistent_notification.create",
]
READ_SERVICES = [
    "weather.get_forecasts",
    "script.turn_on",
    "mqtt.publish",
    "light.turn_on",
    "media_player.join",
    "recorder.purge",
]
SEED = 2481
DEFINITIONS = 400
CALLS = 60
# A second sample gives weight to the accepted wider class F1 (design
# section 8): an old control list with an exact indirect name, direct
# outputs, and calls of that service on the outputs.
F1_DEFINITIONS = 60
F1_SERVICES = ["homeassistant.turn_on", "script.turn_on", "scene.apply"]


def _some[T](rng: random.Random, items: list[T], most: int) -> list[T]:
    return rng.sample(items, rng.randint(0, min(most, len(items))))


def _scope(rng: random.Random) -> dict[str, Any]:
    kind = rng.choice(["all", "entities", "domains", "mixed", "registry"])
    if kind == "all":
        return {"all": True}
    scope: dict[str, Any] = {}
    if kind in {"entities", "mixed"}:
        scope["entities"] = _some(rng, ENTITY_IDS, 4) or ["light.kitchen"]
    if kind in {"domains", "mixed"}:
        scope["domains"] = _some(rng, DOMAINS, 2) or ["light"]
    if kind == "registry":
        key = rng.choice(["areas", "devices", "floors", "labels"])
        values = {
            "areas": ["kitchen", "lounge"],
            "devices": [DEV_KITCHEN, DEV_BEDROOM, DEV_THERMO],
            "floors": ["ground", "upstairs"],
            "labels": ["quiet", "heating"],
        }[key]
        scope[key] = _some(rng, values, 2) or values[:1]
    return scope


def old_definition(rng: random.Random) -> dict[str, Any]:
    """A random old definition: level, scope, services, outputs, inputs."""
    level = rng.choice(["none", "read", "read", "control", "control", "control"])
    if rng.random() < 0.03:
        level = "admin"
    ha: dict[str, Any] = {"level": level}
    if level in {"read", "control"}:
        ha["scope"] = _scope(rng)
        names = CONTROL_SERVICES if level == "control" else READ_SERVICES
        if rng.random() < 0.5:
            ha["services"] = _some(rng, names, 3)
    data = definition(tools__ha=ha)
    if rng.random() < 0.5:
        data["outputs"] = _some(rng, ENTITY_IDS, 3)
    if rng.random() < 0.3:
        data["inputs"] = {"entities": _some(rng, ENTITY_IDS, 2)}
        if rng.random() < 0.3:
            data["inputs"]["devices"] = [DEV_BEDROOM]
    return data


def _fields_of(name: str) -> list[str]:
    domain, service = name.split(".", 1)
    fields = SERVICES[domain][service]["fields"]
    found = [k for k in fields if k != "advanced_fields"]
    found += list(fields.get("advanced_fields", {}).get("fields", {}))
    return found


def _pool(data: dict[str, Any]) -> list[str]:
    """The entities that the definition names, or that its domains hold:
    calls on them reach the deeper rules of the check."""
    ha = data["tools"]["ha"]
    scope = ha.get("scope", {})
    named = set(scope.get("entities", ())) | set(data.get("outputs", ()))
    named |= set(data.get("inputs", {}).get("entities", ()))
    domains = set(scope.get("domains", ()))
    named |= {e for e in ENTITY_IDS if e.split(".", 1)[0] in domains}
    return sorted(named) or ENTITY_IDS


def random_call(rng: random.Random, pool: list[str]) -> dict[str, Any]:
    """A random service call: a service, a target, data and a response.
    Most calls name entities of ``pool`` with a service of their domain."""
    entities = sorted(set(rng.sample(pool, min(len(pool), rng.randint(1, 2)))))
    if rng.random() < 0.2:
        entities = sorted({*entities, rng.choice(ENTITY_IDS)})
    domain = entities[0].split(".", 1)[0]
    own = [n for n in SERVICE_NAMES if n.startswith(f"{domain}.")]
    name = rng.choice(own) if own and rng.random() < 0.7 else rng.choice(SERVICE_NAMES)
    target: dict[str, Any] = {}
    kind = rng.choice(["entities"] * 6 + ["none", "area", "all"])
    if kind == "entities":
        target["entity_id"] = entities
    elif kind == "area":
        target["area_id"] = rng.choice(["kitchen", "lounge"])
    elif kind == "all":
        target["entity_id"] = "all"
    data: dict[str, Any] = {}
    fields = _fields_of(name)
    roll = rng.random()
    if roll < 0.3 and fields:
        data[rng.choice(fields)] = rng.choice([10, "on", rng.choice(pool)])
    elif roll < 0.4:
        data["entities"] = {rng.choice(ENTITY_IDS): "on"}
    elif roll < 0.45:
        data["brightness"] = 10
    if rng.random() < 0.1:
        # The read path: the response-only service of the sample home.
        name, target = "weather.get_forecasts", {"entity_id": ["weather.home"]}
        data = {"type": "daily"} if rng.random() < 0.5 else {}
    return {
        "name": name,
        "target": target,
        "data": data,
        "return_response": rng.random() < 0.5,
    }


@dataclass(frozen=True)
class Decision:
    allowed: bool
    target: Any = None
    entities: frozenset[str] = frozenset()


def _decide(check: Any, scope: Any, call: dict[str, Any]) -> Decision:
    domain, service = call["name"].split(".", 1)
    try:
        prepared = check(
            scope,
            REG,
            KNOWN,
            domain,
            service,
            data=call["data"],
            target=call["target"],
            return_response=call["return_response"],
            group_members=GROUPS,
        )
    except old.ScopeDeniedError, new.ScopeDeniedError, RegistryUnavailableError:
        return Decision(allowed=False)
    return Decision(
        allowed=True,
        target=prepared.target,
        entities=prepared.entities | prepared.data_entities,
    )


def _read(check: Any, scope: Any, entities: list[str]) -> bool:
    try:
        check(scope, entities)
    except old.ScopeDeniedError, new.ScopeDeniedError:
        return False
    return True


def _direct_outputs(data: dict[str, Any]) -> list[str]:
    return [
        e for e in data.get("outputs", ()) if e.split(".", 1)[0] not in INDIRECT_DOMAINS
    ]


def _cases() -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    rng = random.Random(SEED)  # noqa: S311 - a test matrix, not a secret
    cases = []
    for _ in range(DEFINITIONS):
        data = old_definition(rng)
        pool = _pool(data)
        cases.append((data, [random_call(rng, pool) for _ in range(CALLS)]))
    return cases


def f1_definition(rng: random.Random) -> dict[str, Any]:
    """An old control definition with an exact indirect name in its list
    and outputs of a direct domain."""
    services = sorted({rng.choice(F1_SERVICES), *_some(rng, CONTROL_SERVICES, 2)})
    data = definition(
        tools__ha={"level": "control", "scope": _scope(rng), "services": services}
    )
    data["outputs"] = _some(rng, ENTITY_IDS, 3) or ["switch.kettle"]
    return data


def f1_call(rng: random.Random, data: dict[str, Any]) -> dict[str, Any]:
    """A call of an indirect service of the list on the outputs."""
    indirect = [
        n
        for n in data["tools"]["ha"]["services"]
        if n.split(".", 1)[0] in INDIRECT_DOMAINS
    ]
    outputs = data["outputs"]
    return {
        "name": rng.choice(indirect),
        "target": {"entity_id": sorted(set(rng.sample(outputs, 1)))},
        "data": {},
        "return_response": False,
    }


def _f1_cases() -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    rng = random.Random(SEED + 2)  # noqa: S311 - a test matrix, not a secret
    cases = []
    for _ in range(F1_DEFINITIONS):
        data = f1_definition(rng)
        pool = _pool(data)
        calls = [
            f1_call(rng, data) if rng.random() < 0.3 else random_call(rng, pool)
            for _ in range(CALLS)
        ]
        cases.append((data, calls))
    return cases


CASES = _cases()
F1_CASES = _f1_cases()


@dataclass
class Tally:
    """The decisions of the matrix, by class."""

    same: int = 0
    narrowed: int = 0
    widened: int = 0
    f1: int = 0


def _old_control(scope: Any, data: dict[str, Any], entities: frozenset[str]) -> bool:
    """True if the old definition controlled each entity on its own: by
    the control scope, or as an output of a direct domain."""
    outputs = set(_direct_outputs(data))
    return bool(entities) and all(
        (scope.level == "control" and scope.control.contains(e)) or e in outputs
        for e in entities
    )


def _old_service_ok(scope: Any, data: dict[str, Any], name: str, entity: str) -> bool:
    """True if the old model permitted the service ``name`` on ``entity``
    alone: on the control scope by the services list, or on a direct
    output with each direct service."""
    domain = name.split(".", 1)[0]
    listed = data["tools"]["ha"].get("services") or []
    in_control = scope.level == "control" and scope.control.contains(entity)
    if domain in INDIRECT_DOMAINS:
        return in_control and name in listed
    if entity in _direct_outputs(data):
        return True
    return in_control and (not listed or name in listed or f"{domain}.*" in listed)


def _is_f1(
    scope: Any, data: dict[str, Any], name: str, entities: frozenset[str]
) -> bool:
    """True for the accepted wider class F1: an indirect service that the
    old control list names exactly, on entities that the old model either
    permitted it on or that were outputs of a direct domain."""
    domain = name.split(".", 1)[0]
    listed = data["tools"]["ha"].get("services") or []
    outputs = set(_direct_outputs(data))
    return (
        domain in INDIRECT_DOMAINS
        and name in listed
        and all(_old_service_ok(scope, data, name, e) or e in outputs for e in entities)
    )


def _run_matrix(cases: list[tuple[dict[str, Any], list[dict[str, Any]]]]) -> Tally:
    tally = Tally()
    for data, calls in cases:
        before = old.agent_scope(data, REG)
        loaded = AgentDefinition.from_json(json.dumps(data))
        after = new.agent_scope(loaded, REG)
        outputs = _direct_outputs(data)
        ha = data["tools"]["ha"]
        for call in calls:
            was = _decide(old.check_service_call, before, call)
            now = _decide(new.check_service_call, after, call)
            if was == now:
                tally.same += 1
                continue
            context = f"{json.dumps(data)}\n{json.dumps(call)}\n{was}\n{now}"
            assert outputs, f"a decision changed with no outputs:\n{context}"
            if was.allowed and not now.allowed:
                assert ha.get("services"), f"narrowed with no list:\n{context}"
                assert ha["level"] in {"read", "control"}, context
                tally.narrowed += 1
            elif now.allowed and not was.allowed:
                assert _old_control(before, data, now.entities), f"widened:\n{context}"
                name = call["name"]
                if all(_old_service_ok(before, data, name, e) for e in now.entities):
                    tally.widened += 1
                else:
                    assert _is_f1(before, data, name, now.entities), (
                        f"widened to a service the old model refused:\n{context}"
                    )
                    tally.f1 += 1
            else:
                pytest.fail(f"the prepared call changed:\n{context}")
    return tally


def test_matrix_decides_alike() -> None:
    """Old and new decide alike, with the listed exceptions.

    - Exact: each definition with no output of a direct domain.
    - Narrowed (new denies, old permits), only with direct outputs:
      at ``control`` with a services list (the list now limits the former
      outputs too), and at ``read`` with a services list (the list goes).
    - Widened (new permits, old denies), only with direct outputs: a call
      on entities that the old definition each controlled, by the control
      scope or as an output, but not in one call. For example a former
      output and an entity of the control scope in one target, a group
      output whose member is in the control scope, or service data that
      names a former output of another domain. The call never names an
      entity that the old definition could not control. The old model
      permitted the service on each entity alone.
    - F1, the accepted wider class: an indirect service that the old
      control list names exactly now also acts on a former output. Each
      such entity was controllable alone, and the new model permits each
      permitted service on each control target. No other wider decision
      uses a service that the old model refused on an entity.
    """
    tally = _run_matrix(CASES)
    # The matrix must exercise each class, and mostly the exact one.
    print(tally)
    assert tally.same > 20 * (tally.narrowed + tally.widened + tally.f1)
    assert tally.narrowed > 0


def test_matrix_f1_class() -> None:
    """The weighted sample finds the accepted class F1 and no other wider
    decision on a service that the old model refused."""
    tally = _run_matrix(F1_CASES)
    print(tally)
    assert tally.f1 > 0


def test_f1_indirect_service_on_a_former_output() -> None:
    """The fixed probe of the review (F1). The old check refused
    ``homeassistant.turn_on`` on the output ``switch.kettle``. The new
    check permits it on the control path: ``switch.kettle`` is a control
    target, and the services name ``homeassistant.turn_on`` exactly. This
    is the accepted behaviour of design section 8."""
    data = definition(
        tools__ha={
            "level": "control",
            "scope": {"entities": ["light.kitchen"]},
            "services": ["light.turn_on", "homeassistant.turn_on"],
        }
    )
    data["outputs"] = ["switch.kettle"]
    call: dict[str, Any] = {
        "name": "homeassistant.turn_on",
        "target": {"entity_id": ["switch.kettle"]},
        "data": {},
        "return_response": False,
    }
    before = old.agent_scope(data, REG)
    with pytest.raises(old.ScopeDeniedError) as denied:
        old.check_service_call(
            before,
            REG,
            KNOWN,
            "homeassistant",
            "turn_on",
            target=call["target"],
            group_members=GROUPS,
        )
    assert denied.value.code == "indirect_service"
    after = new.agent_scope(AgentDefinition.from_json(json.dumps(data)), REG)
    prepared = new.check_service_call(
        after,
        REG,
        KNOWN,
        "homeassistant",
        "turn_on",
        target=call["target"],
        group_members=GROUPS,
    )
    assert prepared.path == "control"
    assert prepared.entities == {"switch.kettle"}
    assert _is_f1(before, data, call["name"], prepared.entities)


def test_matrix_reads_alike() -> None:
    """The read check decides alike, except that control implies read: an
    old definition at the level ``none`` with direct outputs now reads
    them, and its inputs, with the HA tools."""
    rng = random.Random(SEED + 1)  # noqa: S311 - a test matrix, not a secret
    for data, _calls in CASES:
        before = old.agent_scope(data, REG)
        after = new.agent_scope(AgentDefinition.from_json(json.dumps(data)), REG)
        for _ in range(10):
            entities = rng.sample(ENTITY_IDS, rng.randint(1, 2))
            was = _read(old.check_read, before, entities)
            now = _read(new.check_read, after, entities)
            if was == now:
                continue
            context = f"{json.dumps(data)}\n{entities}"
            assert now, f"read narrowed:\n{context}"
            assert data["tools"]["ha"]["level"] == "none", context
            # The inputs become readable by the HA tools too.
            assert before.read.covers(entities), context


def test_matrix_tool_flags() -> None:
    """``tools.enabled("ha")`` and ``can_call_services`` follow the level,
    and the outputs at the level ``none`` (control implies read)."""
    for data, _calls in CASES:
        before = old.agent_scope(data, REG)
        loaded = AgentDefinition.from_json(json.dumps(data))
        after = new.agent_scope(loaded, REG)
        level = data["tools"]["ha"]["level"]
        outputs = bool(_direct_outputs(data))
        # At ``none``, an output of an indirect domain permitted no call.
        assert after.can_call_services == (
            before.can_call_services and (level != "none" or outputs)
        )
        assert loaded.tools.enabled("ha") == (level != "none" or outputs)
        assert after.admin == (level == "admin")


def test_new_saves_use_the_new_form() -> None:
    """A converted definition dumps the new form, and loads to the same
    definition."""
    for data, _calls in CASES[:50]:
        loaded = AgentDefinition.from_json(json.dumps(data))
        dumped = loaded.to_data()
        assert "outputs" not in dumped
        assert set(dumped["tools"]["ha"]) == {"read", "control", "services", "admin"}
        assert AgentDefinition.from_json(loaded.to_json()) == loaded
        again = AgentDefinition.model_validate(data, strict=False, by_alias=True)
        assert again == loaded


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


def test_sub_agent_keeps_parent_exceptions() -> None:
    parent = AgentDefinition.from_json(
        json.dumps(
            definition(
                tools__ha={
                    "control": {"all": True, "except": {"labels": ["quiet"]}},
                }
            )
        )
    )
    child = AgentDefinition.from_json(
        json.dumps(
            definition(
                tools__ha={
                    "read": {"all": True},
                    "control": {"all": True},
                }
            )
        )
    )
    errors = bound_errors(child, parent)
    for key in ("read", "control"):
        assert any(e["loc"] == ["tools", "ha", key, "except", "labels"] for e in errors)


@pytest.mark.parametrize(
    "independent", [{"all": True}, {"domains": ["light"]}, {"entities": ["light.hall"]}]
)
def test_child_keeps_independent_read(independent: dict[str, Any]) -> None:
    ha = {
        "read": independent,
        "control": {"all": True, "except": {"entities": ["light.hall"]}},
    }
    agent = AgentDefinition.from_json(json.dumps(definition(tools__ha=ha)))
    assert not [err for err in bound_errors(agent, agent) if "except" in err["loc"]]


def test_optional_ha_limit_serialization_and_inheritance() -> None:
    data = definition()
    default = AgentDefinition.from_json(json.dumps(data))
    assert "max_ha_changes" not in json.loads(default.to_json())["guardrails"]
    parent = AgentDefinition.from_json(
        json.dumps(definition(guardrails__max_ha_changes=0))
    )
    for guardrails in ({}, {"max_ha_changes": None}):
        child = inherit_limits({"guardrails": guardrails}, parent)
        assert child["guardrails"]["max_ha_changes"] == 0
    assert parent.to_data()["guardrails"]["max_ha_changes"] == 0


def test_parent_input_gives_read_independently_of_control() -> None:
    parent = AgentDefinition.from_json(
        json.dumps(
            definition(
                inputs__entities=["light.hall"],
                tools__ha={"control": {"all": True, "except": {"domains": ["light"]}}},
            )
        )
    )
    child = AgentDefinition.from_json(
        json.dumps(
            definition(
                tools__ha={"read": {"entities": ["light.hall"]}},
            )
        )
    )
    assert not [err for err in bound_errors(child, parent) if "except" in err["loc"]]
