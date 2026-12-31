"""TASK-210.42: the pure rules of the undo of a grant (``undo.plan``).

Each test holds one rule of the module text of ``hagent_app.machine.undo``.
The last test is a property test: random grants, edits and undos, checked
against ``check_service_call`` and ``agent_scope``, the rules that the app
applies to each call of the agent.
"""

from __future__ import annotations

import json
import random
from typing import Any

import pytest
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import DefinitionInvalidError
from hagent_app.machine import grants, undo
from hagent_app.machine.grants import Access, HAView, RequestError
from hagent_app.tools.registry import RegistrySnapshot
from hagent_app.tools.scope import (
    AgentScope,
    ScopeDeniedError,
    agent_scope,
    check_read,
    check_service_call,
)
from helpers.agents import definition
from helpers.home import DEV_KITCHEN, ENTITIES, snapshot

KNOWN = frozenset(e["entity_id"] for e in ENTITIES)
SNAPSHOT = snapshot()


def _def(
    level: str,
    entities: tuple[str, ...] = (),
    *,
    domains: tuple[str, ...] = (),
    inputs: tuple[str, ...] = (),
    services: tuple[str, ...] = (),
) -> AgentDefinition:
    ha = {
        "level": level,
        "scope": {"entities": list(entities), "domains": list(domains)},
        "services": list(services),
    }
    data = definition(tools__ha=ha, inputs__entities=list(inputs))
    return AgentDefinition.from_json(json.dumps(data))


def _new(  # noqa: PLR0913 - the parts of the new form
    read: tuple[str, ...] = (),
    control: tuple[str, ...] = (),
    *,
    control_domains: tuple[str, ...] = (),
    inputs: tuple[str, ...] = (),
    any_: bool = True,
    allow: tuple[str, ...] = (),
) -> AgentDefinition:
    """A definition in the new form of TASK-248."""
    ha = {
        "read": {"entities": list(read)},
        "control": {"entities": list(control), "domains": list(control_domains)},
        "services": {"any": any_, "allow": list(allow)},
    }
    data = definition(tools__ha=ha, inputs__entities=list(inputs))
    return AgentDefinition.from_json(json.dumps(data))


def _plan(*versions: AgentDefinition, later: tuple[Any, ...] = ()) -> undo.Plan:
    """The undo of the grant of the second version. The first version is
    V-1 (number 1)."""
    history = [undo.Version(n, d) for n, d in enumerate(versions, start=1)]
    return undo.plan(history, later, SNAPSHOT, KNOWN)


def _later(request_id: str, **ha: Any) -> undo.LaterGrant:
    """A stored grant; ``level`` gives the old form."""
    return undo.LaterGrant.from_json(request_id, ha)


def _problem(
    *versions: AgentDefinition, result: AgentDefinition, later: tuple[Any, ...] = ()
) -> str | None:
    return undo._problem(list(versions), result, SNAPSHOT, KNOWN, later)


# ------------------------------------------------------------ the check


def test_the_check_refuses_a_wider_entity_access() -> None:
    """The guard: the result never gives an entity that the current
    definition does not give."""
    before = _def("control", ("light.kitchen",))
    grant = _def("control", ("light.kitchen", "light.hall"))
    wider = _def("control", ("light.kitchen", "light.hall", "lock.front"))
    assert _problem(before, grant, result=wider) == "it would give read of lock.front"


def test_the_check_refuses_a_wider_service() -> None:
    before = _def("control", ("light.kitchen",), services=("light.turn_on",))
    result = _def(
        "control", ("light.kitchen",), services=("light.turn_on", "light.toggle")
    )
    assert _problem(before, before, result=result) == (
        "it would permit light.toggle on light.kitchen"
    )


def test_the_check_keeps_a_service_that_the_grant_did_not_change() -> None:
    services = ("light.turn_on", "light.turn_off")
    before = _def("control", ("light.kitchen",), services=services)
    grant = _def("control", ("light.kitchen", "light.hall"), services=services)
    result = _def("control", ("light.kitchen",), services=("light.turn_on",))
    assert _problem(before, grant, result=result) == (
        "it would take light.turn_off on light.kitchen away, and the grant did "
        "not give it"
    )


def test_the_check_keeps_the_entities_of_a_later_grant() -> None:
    before = _def("control", ("light.kitchen",))
    grant = _def("control", ("light.kitchen",), domains=("light",))
    result = _def("control", ("light.kitchen",))
    later = (_later("req-b", level="control", control={"entities": ["light.lounge"]}),)
    found = _problem(before, grant, result=result, later=later)
    assert found == "it would take read of light.lounge away from the grant of req-b"


# ------------------------------------------------------------ the plan


def test_any_back_never_opens_a_data_only_service() -> None:
    """Review B1: ``READ_ALLOWLIST`` opens ``weather.get_forecasts`` on
    each read entity of an agent with no control target. A first control
    grant with a service set ``any`` false. A later grant reads
    ``weather.home``. Without the control target, the read path opens on
    ``weather.home`` whatever ``any`` is (TASK-248.1 review, F4). The undo
    keeps the control target and ``any`` with the reason, and takes the
    service back (TASK-248.2)."""
    before = _new(("lock.front",))
    grant = _new(("lock.front",), ("light.hall",), any_=False, allow=("light.turn_on",))
    current = _new(
        ("lock.front", "weather.home"),
        ("light.hall",),
        any_=False,
        allow=("light.turn_on",),
    )
    found = _plan(before, grant, current)
    assert found.taken == ("light.turn_on",)
    kept = dict(found.kept)
    assert "weather.get_forecasts on weather.home" in kept["light.hall"]
    assert "no control target" in kept["light.hall"]
    assert "any service" in kept
    after = found.definition.tools.ha
    assert after.control.entities == ("light.hall",)
    assert (after.services.any_, after.services.allow) == (False, ())
    scope = agent_scope(found.definition, SNAPSHOT)
    for response in (False, True):
        with pytest.raises(ScopeDeniedError):
            check_service_call(
                scope,
                SNAPSHOT,
                KNOWN,
                "weather",
                "get_forecasts",
                data={"type": "daily"},
                target={"entity_id": "weather.home"},
                return_response=response,
            )


def test_the_control_part_stays_only_when_another_part_goes() -> None:
    """The same case with no service in the grant: the undo would take
    nothing back. It is refused, so that the request does not open again
    while the grant holds."""
    before = _new(("lock.front",))
    grant = _new(("lock.front",), ("light.hall",), any_=False)
    current = _new(("lock.front", "weather.home"), ("light.hall",), any_=False)
    with pytest.raises(RequestError) as err:
        _plan(before, grant, current)
    assert err.value.code == "conflict"
    assert "weather.get_forecasts on weather.home" in err.value.message


def test_an_undo_of_an_old_level_rise_moves_the_scope_back() -> None:
    """A grant of the old model raised the level: V holds the read scope
    of V-1 in ``control``. The undo moves it back to ``read``
    (TASK-248.2)."""
    before = _def("read", ("lock.front",))
    grant = _def("control", ("lock.front", "light.hall"), services=("light.turn_on",))
    found = _plan(before, grant)
    assert found.taken == (
        "any service",
        "lock.front (control back to read only)",
        "light.hall",
        "light.turn_on",
    )
    assert found.kept == ()
    after = found.definition.tools.ha
    assert after.read.entities == ("lock.front",)
    assert after.control.empty
    assert after == before.tools.ha
    scope = agent_scope(found.definition, SNAPSHOT)
    assert scope.read.contains("lock.front")
    assert not scope.control.contains("lock.front")


def test_a_domain_stays_for_an_entity_of_a_later_grant() -> None:
    """Review I1: a later grant names an entity that the domain of this
    grant covers. The domain stays, and the kept part names the grant."""
    before = _def("control", ("light.kitchen",))
    grant = _def("control", ("light.kitchen",), domains=("light",))
    current = _def("control", ("light.kitchen",), domains=("light",))
    later = (_later("req-b", level="control", control={"entities": ["light.lounge"]}),)
    found = _plan(before, grant, current, later=later)
    assert found.taken == ()
    assert found.kept == (("light.*", "the grant of req-b needs read of light.lounge"),)


def test_any_stays_for_a_later_grant() -> None:
    """A later grant of control keeps the ``any`` of this grant."""
    before = _new(("light.kitchen",), any_=False)
    grant = _new(("light.kitchen",), ("light.hall",))
    current = _new(("light.kitchen",), ("light.hall", "lock.front"))
    later = (_later("req-b", level="control", control={"entities": ["lock.front"]}),)
    found = _plan(before, grant, current, later=later)
    assert ("any service", "the grant of req-b needs it") in found.kept
    assert found.taken == ("light.hall",)


def test_the_last_scope_target_makes_the_inputs_the_scope() -> None:
    """The rule of /permissions: with no scope target left, the inputs
    become the read scope."""
    before = _def("control", ("light.kitchen",), inputs=("sensor.lounge_temp",))
    grant = _def(
        "control", ("light.kitchen", "light.hall"), inputs=("sensor.lounge_temp",)
    )
    current = _def("control", ("light.hall",), inputs=("sensor.lounge_temp",))
    found = _plan(before, grant, current)
    after = found.definition
    assert after.tools.ha.read.entities == ("sensor.lounge_temp",)
    assert (after.tools.ha.access_level, after.inputs.entities) == ("read", ())


def test_no_registry_refuses_the_undo() -> None:
    before = _def("control", ("light.kitchen",))
    grant = _def("control", ("light.kitchen", "light.hall"))
    history = [undo.Version(1, before), undo.Version(2, grant)]
    with pytest.raises(RequestError) as err:
        undo.plan(history, (), None, KNOWN)
    assert err.value.code == "ha_unavailable"


# ------------------------------------------------------------ property

ENTS = [*sorted(KNOWN - {"script.morning", "automation.wake"}), "light.ghost"]
DOMS = ["light", "switch", "sensor", "lock", "weather"]
SVCS = [
    "light.turn_on",
    "light.turn_off",
    "switch.turn_on",
    "lock.unlock",
    "weather.get_forecasts",
    "climate.set_temperature",
]
CALLS = [*SVCS, "light.toggle", "switch.turn_off", "lock.lock"]
DATA = {"weather.get_forecasts": {"type": "daily"}}
SEEDS = 15


def _calls(scope: AgentScope, reg: RegistrySnapshot) -> frozenset[str]:
    """Each (service, entity) call that the scope permits, by the check of
    the app."""
    found = set()
    for name in CALLS:
        domain, _, service = name.partition(".")
        for entity in ENTS:
            for response in (False, True):
                try:
                    check_service_call(
                        scope,
                        reg,
                        KNOWN,
                        domain,
                        service,
                        data=DATA.get(name),
                        target={"entity_id": entity},
                        return_response=response,
                    )
                except ScopeDeniedError:
                    continue
                found.add(f"{name}@{entity}")
                break
    return frozenset(found)


def _access(
    d: AgentDefinition,
) -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    scope = agent_scope(d, SNAPSHOT)
    permitted = set()
    for entity in ENTS:
        try:
            check_read(scope, [entity])
        except ScopeDeniedError:
            continue
        permitted.add(entity)
    read = frozenset(permitted)
    control = frozenset(e for e in ENTS if scope.control.contains(e))
    return read, control, _calls(scope, SNAPSHOT)


def _edit(rng: random.Random, d: AgentDefinition) -> AgentDefinition:
    data = d.to_data()
    ha = data["tools"]["ha"]
    lists = [
        (ha["read"]["entities"], ENTS),
        (ha["control"]["entities"], ENTS),
        (ha["control"]["domains"], DOMS),
        (data["inputs"]["entities"], ENTS),
        (ha["services"]["allow"], SVCS),
    ]
    choice = rng.randrange(6)
    if choice == 5:
        ha["services"]["any"] = not ha["services"]["any"]
    else:
        target, pool = lists[choice]
        name = rng.choice(pool)
        if name in target:
            target.remove(name)
        else:
            target.append(name)
    try:
        return AgentDefinition.model_validate(data, strict=False, by_alias=True)
    except ValueError:
        return d


def _request(rng: random.Random) -> dict[str, Any]:
    level = rng.choice(["read", "control"])
    ha: dict[str, Any] = {"level": level}
    if read := rng.sample(ENTS, rng.randrange(3)):
        ha["read"] = {"entities": read}
    if level == "control":
        ha["control"] = {"entities": rng.sample(ENTS, rng.randrange(1, 3))}
        if rng.random() < 0.3:
            ha["control"]["domains"] = [rng.choice(DOMS)]
        if rng.random() < 0.7:
            pool = [s for s in SVCS if not s.startswith("climate.")]
            ha["services"] = rng.sample(pool, rng.randrange(1, 3))
    if rng.random() < 0.25:
        # TASK-248.2: a request for ``any``.
        ha["services"] = {"any": True, "allow": ha.get("services", [])}
    return ha


def _sequence(
    rng: random.Random,
) -> tuple[list[AgentDefinition], list[tuple[int, str, Access]]] | None:
    level = rng.choice(["read", "control"])
    services = rng.sample(SVCS, rng.randrange(2)) if level == "control" else []
    try:
        current = _def(
            level,
            tuple(rng.sample(ENTS, rng.randrange(1, 3))),
            inputs=tuple(rng.sample(ENTS, rng.randrange(2))),
            services=tuple(services),
        )
    except ValueError:
        return None
    versions = [current]
    granted: list[tuple[int, str, Access]] = []
    view = HAView(SNAPSHOT, KNOWN)
    for step in range(rng.randrange(1, 7)):
        if rng.random() < 0.55:
            try:
                asked = grants.without_held(
                    grants.parse_access(_request(rng)), current, SNAPSHOT
                )
                if asked is None:
                    continue
                _, new = grants.merge(asked, asked, current, len(versions), view)
            except RequestError, DefinitionInvalidError:
                continue
            if new != current:
                versions.append(new)
                granted.append((len(versions), f"req-{step}", asked))
        else:
            new = _edit(rng, current)
            if new == current:
                continue
            versions.append(new)
        current = versions[-1]
    return versions, granted


def _broken(seed: int, edit: str) -> str | None:
    """The first rule that the undo of one random grant breaks."""
    rng = random.Random(seed)  # noqa: S311 - a test with a fixed seed
    found = _sequence(rng)
    if found is None or not found[1]:
        return None
    versions, granted = found
    if edit != "original":
        data = versions[-1].to_data()
        data["inputs"]["devices"] = [DEV_KITCHEN]
        if edit == "none":
            data["tools"]["ha"] = {}
            data["inputs"]["entities"] = ["sensor.lounge_temp"]
        versions.append(AgentDefinition.from_json(json.dumps(data)))
    number, _, _ = rng.choice(granted)
    later = [
        undo.LaterGrant(i, a, needs_any=bool(a.control or a.any_))
        for n, i, a in granted
        if n > number
    ]
    history = [
        undo.Version(n, versions[n - 1]) for n in range(number - 1, len(versions) + 1)
    ]
    try:
        result = undo.plan(history, later, SNAPSHOT, KNOWN)
    except RequestError, DefinitionInvalidError:
        return None
    before, grant = _access(versions[number - 2]), _access(versions[number - 1])
    now, after = _access(versions[-1]), _access(result.definition)
    for i, what in enumerate(("read", "control", "call")):
        if wider := after[i] - now[i]:
            return f"seed {seed}: the undo gives {what} {sorted(wider)[0]}"
    for i, what in enumerate(("read", "control")):
        same = {e for e in ENTS if (e in before[i]) == (e in grant[i])}
        if changed := (after[i] ^ now[i]) & same:
            return f"seed {seed}: the undo changes {what} of {sorted(changed)[0]}"
    for _, request_id, access in (g for g in granted if g[0] > number):
        for entity in (*access.read.entities, *access.control.entities):
            for i, what in enumerate(("read", "control")):
                if entity in now[i] and entity not in after[i]:
                    return f"seed {seed}: {request_id} loses {what} of {entity}"
    return None


@pytest.mark.parametrize("edit", ["original", "none", "device"])
def test_random_grants_edits_and_undos_keep_the_rules(edit: str) -> None:
    """The undo never widens the access (entities and calls), keeps each
    entity that the grant did not change, and keeps the entities of the
    later grants."""
    broken = [
        found for seed in range(SEEDS) if (found := _broken(seed, edit)) is not None
    ]
    assert broken == []
