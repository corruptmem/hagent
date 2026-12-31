"""TASK-210.17 and TASK-248.2: the pure rules of a harness request for HA
scope (design-machine section 5.10): the form, the held parts, the subset
of decision D8, the grant on the current definition and the version note.

A request has no level (TASK-248.2). ``_ha`` still sends the old field
``level``: the app checks it and drops it, as for an old client."""

from __future__ import annotations

import json
from typing import Any

import pytest
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import DefinitionInvalidError
from hagent_app.machine import grants
from hagent_app.machine.grants import Access, HAView, RequestError
from hagent_app.machine.request_kinds import parse_request
from hagent_app.tools.scope import NOTHING, agent_scope, service_permitted
from helpers.agents import definition
from helpers.home import ENTITIES, snapshot

KNOWN = frozenset(e["entity_id"] for e in ENTITIES)


def _view() -> HAView:
    return HAView(snapshot(), KNOWN)


def _def(**changes: Any) -> AgentDefinition:
    return AgentDefinition.from_json(json.dumps(definition(**changes)))


def _ha(level: str = "read", **parts: Any) -> dict[str, Any]:
    return {"level": level, **parts}


def _access(level: str = "read", **parts: Any) -> Access:
    return grants.parse_access(_ha(level, **parts))


def _scope(level: str, services: list[str] | None = None, **scope: Any) -> Any:
    return {"level": level, "scope": scope, "services": services or []}


def _code(call: Any, *args: Any) -> str:
    with pytest.raises(RequestError) as err:
        call(*args)
    return err.value.code


# ------------------------------------------------------------------ form


@pytest.mark.parametrize(
    ("ha", "code"),
    [
        (_ha("admin"), "request_not_allowed"),
        (_ha("none"), "request_not_allowed"),
        (_ha(all=True), "request_not_allowed"),
        (_ha(read={"all": True}), "request_not_allowed"),
        (_ha("control", control={"all": True}), "request_not_allowed"),
        (_ha(services={"any": "yes"}), "bad_request"),
        (_ha(services={"any": True, "deny": []}), "bad_request"),
        (_ha(services="light.turn_on"), "bad_request"),
        (_ha(services={"allow": ["script.*"]}), "request_not_allowed"),
        (_ha("control", services=["script.*"]), "request_not_allowed"),
        (_ha("control", services=["light.*"]), "bad_request"),
        (_ha("write"), "bad_request"),
        (_ha(read={"areas": ["kitchen"]}), "bad_request"),
        (_ha(read={"entities": ["Light.Hall"]}), "bad_request"),
        (_ha(read={"entities": ["light.hall\n"]}), "bad_request"),
        (_ha(read={"entities": "light.hall"}), "bad_request"),
        (_ha(read={"domains": ["light.hall"]}), "bad_request"),
        (_ha(read={"entities": [f"light.a{i}" for i in range(201)]}), "bad_request"),
        (_ha(read={"domains": [f"d{i}" for i in range(21)]}), "bad_request"),
        (_ha(services=[f"light.s{i}" for i in range(51)]), "bad_request"),
        (_ha(), "bad_request"),
        (None, "bad_request"),
    ],
)
def test_a_wrong_access_is_refused(ha: Any, code: str) -> None:
    body = {"kind": "ha_scope", "reason": "I need it.", "ha": ha}
    assert _code(parse_request, body) == code


# ------------------------------------------------------------------ held parts


def test_the_held_parts_go() -> None:
    current = _def(
        tools__ha=_scope("control", areas=["kitchen"]),
        inputs={"entities": ["sensor.lounge_temp"], "devices": []},
    )
    asked = _access(
        "control",
        read={"entities": ["sensor.lounge_temp", "climate.lounge", "light.hall"]},
        control={"entities": ["light.kitchen", "light.hall"]},
        services=["light.turn_on"],
    )
    left = grants.without_held(asked, current, snapshot())
    # light.hall is in control, so it is not in read again. ``any`` is on,
    # but only an exact name in allow holds light.turn_on: an exact name
    # permits more (TASK-248.2).
    assert left == Access(
        grants.Targets(("climate.lounge",)),
        grants.Targets(("light.hall",)),
        ("light.turn_on",),
    )
    asked = _access(
        read={"entities": ["climate.lounge"]},
        control={"entities": ["light.kitchen"]},
    )
    assert grants.without_held(asked, current, snapshot()) == Access(
        grants.Targets(("climate.lounge",))
    )
    held = _access(
        control={"entities": ["light.kitchen"]}, services={"any": True, "allow": []}
    )
    assert grants.without_held(held, current, snapshot()) is None
    listed = _def(tools__ha=_scope("control", ["light.turn_on"], areas=["kitchen"]))
    named = _access(services={"any": True, "allow": ["light.turn_on"]})
    assert grants.without_held(named, listed, snapshot()) == Access(any_=True)
    # ``any`` of a read agent has no effect, so it does not hold ``any``.
    reader = _def(tools__ha=_scope("read", entities=["light.kitchen"]))
    assert reader.tools.ha.services.any_
    wants = _access(control={"entities": ["light.hall"]}, services={"any": True})
    left = grants.without_held(wants, reader, snapshot())
    assert left is not None
    assert left.any_
    admin = _def(tools__ha={"level": "admin", "scope": {}, "services": []})
    assert grants.without_held(named, admin, snapshot()) is None


# ------------------------------------------------------------------ grant


def test_a_read_grant_goes_into_the_scope() -> None:
    asked = _access(
        read={"entities": ["light.hall"], "domains": ["sensor"]},
        services=["media_player.browse_media"],
    )
    grant, merged = grants.merge(asked, asked, _def(), 3, _view())
    assert grant.base_version == 3
    ha = merged.tools.ha
    assert ha.read.entities == ("light.hall",)
    assert ha.read.domains == ("sensor",)
    # Exactly the approved parts: no ``any`` (TASK-248.2).
    assert (ha.services.any_, ha.services.allow) == (
        False,
        ("media_player.browse_media",),
    )
    assert agent_scope(merged, snapshot()).control == NOTHING
    assert grant.to_json() == {
        "base_version": 3,
        "read_add": {"entities": ["light.hall"], "domains": ["sensor"]},
        "control_add": {"entities": [], "domains": []},
        "services_add": ["media_player.browse_media"],
        "services_any": {"from": False, "to": False},
        "changes": [
            "Read: 1 entity and 1 domain",
            "Services: media_player.browse_media",
        ],
    }


def test_a_control_grant_controls_only_the_granted_targets() -> None:
    """TASK-248.1: no level rise. The grant adds the granted targets to the
    control scope; the read scope stays read only."""
    current = _def(tools__ha=_scope("read", entities=["lock.front"], areas=["kitchen"]))
    asked = _access("control", control={"entities": ["light.hall"]})
    grant, merged = grants.merge(asked, asked, current, 1, _view())
    assert grant.control_add.entities == ("light.hall",)
    assert grant.read_add == grants.Targets()
    # The old read scope converted to ``any`` (TASK-248.1). It had no
    # effect with no control target, and a first control keeps it only when
    # the operator approves it.
    assert (grant.any_from, grant.any_to) == (True, False)
    assert grant.changes == (
        "Control: 1 entity",
        "Any service: off (it had no effect with no control target; the agent "
        "calls only the listed services)",
        "No service: the agent cannot call a service on the new control targets",
        "Read data services: with a control target, a data service on a read "
        "target (for example weather.get_forecasts) needs a listed service",
    )
    assert merged.tools.ha.services.empty
    control = agent_scope(merged, snapshot()).control
    assert control.contains("light.hall")
    assert not control.contains("lock.front")
    assert not control.contains("light.kitchen")
    # The app cannot resolve the area scope while HA is not loaded.
    view = HAView(None, KNOWN)
    assert _code(grants.merge, asked, asked, current, 1, view) == "ha_unavailable"


def test_a_granted_service_never_takes_any_away() -> None:
    """TASK-248.2: an approval adds the names to ``allow`` and keeps
    ``any``. The old rule (the first entry limits the agent) is gone."""
    current = _def(tools__ha=_scope("control", entities=["light.hall"]))
    asked = _access("control", services=["light.turn_on", "script.morning"])
    assert grants.without_held(asked, current, snapshot()) == asked
    grant, merged = grants.merge(asked, asked, current, 1, _view())
    assert grant.services_add == ("light.turn_on", "script.morning")
    assert grant.changes == (
        "Services: light.turn_on, script.morning",
        "Indirect services: script.morning (each can run with no target)",
    )
    services = merged.tools.ha.services
    assert services.any_
    assert services.allow == ("light.turn_on", "script.morning")
    assert service_permitted(services, "light", "turn_off")
    assert service_permitted(services, "script", "morning")
    assert not service_permitted(services, "script", "evening")


# ------------------------------------------------------------------ subset

ASKED = _access(
    "control",
    read={"entities": ["sensor.lounge_temp"]},
    control={"entities": ["light.hall", "light.kitchen"], "domains": ["switch"]},
    services=["light.turn_on", "switch.turn_on"],
)


@pytest.mark.parametrize(
    ("subset", "name"),
    [
        (_ha(read={"entities": ["lock.front"]}), "lock.front"),
        (_ha(read={"domains": ["light"]}), "light"),
        (
            _ha("control", control={"entities": ["sensor.lounge_temp"]}),
            "sensor.lounge_temp",
        ),
        (_ha("control", control={"domains": ["light"]}), "light"),
        (_ha("control", services=["light.turn_off"]), "light.turn_off"),
        (_ha("control"), "subset"),
        (_ha("admin", services=["light.turn_on"]), "admin"),
        (_ha(services={"any": True, "allow": []}), "any"),
    ],
)
def test_a_subset_must_be_a_part_of_the_request(subset: Any, name: str) -> None:
    with pytest.raises(RequestError) as err:
        grants.parse_subset(subset, ASKED)
    assert err.value.code == "bad_request"
    assert name in err.value.message


def test_read_only_means_read_only() -> None:
    """The operator grants a control entity for read only. No rule of the
    merge may then make it controllable."""
    subset = grants.parse_subset(
        _ha(
            "control",
            read={"entities": ["light.hall"]},
            control={"entities": ["light.kitchen"]},
            services=list(ASKED.services),
        ),
        ASKED,
    )
    _, merged = grants.merge(ASKED, subset, _def(), 1, _view())
    scope = agent_scope(merged, snapshot())
    assert scope.read.contains("light.hall")
    assert not scope.control.contains("light.hall")
    # The current read scope holds it. No level rise exists (TASK-248.1),
    # so it stays read only.
    current = _def(tools__ha=_scope("read", entities=["light.hall"]))
    _, merged = grants.merge(ASKED, subset, current, 1, _view())
    assert not agent_scope(merged, snapshot()).control.contains("light.hall")
    # A domain of the subset would give control.
    asked = _access(
        "control", control={"entities": ["light.hall"], "domains": ["light"]}
    )
    both = _ha(
        "control",
        read={"entities": ["light.hall"]},
        control={"domains": ["light"]},
    )
    assert _code(grants.parse_subset, both, asked) == "bad_request"


@pytest.mark.parametrize(
    ("scope", "control", "subset", "name"),
    [
        # A refused entity in the current scope.
        (
            {"entities": ["lock.front"]},
            {"entities": ["light.hall", "lock.front"]},
            _ha("control", control={"entities": ["light.hall"]}),
            "lock.front",
        ),
        # A refused entity that an area of the current scope holds.
        (
            {"areas": ["kitchen"]},
            {"entities": ["light.hall", "light.kitchen"]},
            _ha("control", control={"entities": ["light.hall"]}),
            "light.kitchen",
        ),
        # A refused entity in a domain that the subset controls.
        (
            {"entities": ["sensor.lounge_temp"]},
            {"entities": ["light.hall"], "domains": ["light"]},
            _ha("control", control={"domains": ["light"]}),
            "light.hall",
        ),
        # A domain for read only.
        (
            {"domains": ["light"]},
            {"entities": ["switch.kettle"], "domains": ["light"]},
            _ha(
                "control",
                read={"domains": ["light"]},
                control={"entities": ["switch.kettle"]},
            ),
            "light",
        ),
        # A refused domain.
        (
            {"domains": ["light"]},
            {"entities": ["switch.kettle"], "domains": ["light"]},
            _ha("control", control={"entities": ["switch.kettle"]}),
            "light",
        ),
        # The scope holds one entity of the refused domain, by its ID or
        # through an area.
        (
            {"entities": ["light.bedroom"]},
            {"entities": ["light.hall"], "domains": ["light"]},
            _ha("control", control={"entities": ["light.hall"]}),
            "light.bedroom",
        ),
        (
            {"areas": ["kitchen"]},
            {"entities": ["lock.front"], "domains": ["light"]},
            _ha("control", control={"entities": ["lock.front"]}),
            "light.kitchen",
        ),
        # The scope holds everything.
        (
            {"all": True},
            {"entities": ["light.hall"], "domains": ["lock"]},
            _ha("control", control={"entities": ["light.hall"]}),
            "lock",
        ),
    ],
)
def test_a_partial_control_grant_never_gives_control_of_a_refused_part(
    scope: Any, control: Any, subset: Any, name: str
) -> None:
    """Review B1, on the model of TASK-248.1: no level rise. A refused part
    stays out of the control scope. Only a domain of the subset can hold
    it; the app then refuses the subset."""
    current = _def(tools__ha=_scope("read", **scope))
    asked = _access("control", control=control)
    granted = grants.parse_subset(subset, asked)
    in_domain = name.split(".", 1)[0] in granted.control.domains
    if in_domain:
        with pytest.raises(RequestError) as err:
            grants.merge(asked, granted, current, 1, _view())
        assert err.value.code == "bad_request"
        assert name in err.value.message
    else:
        _, merged = grants.merge(asked, granted, current, 1, _view())
        after = agent_scope(merged, snapshot()).control
        held = after.contains(name) if "." in name else name in after.domains
        assert not held
        assert not after.all
    # The full approval works, and the agent then controls the part.
    _, merged = grants.merge(asked, asked, current, 1, _view())
    assert merged.tools.ha.access_level == "control"


@pytest.mark.parametrize("current", [None, "read", "control"])
def test_a_refused_service_never_opens_all_services(current: str | None) -> None:
    """Review B2: ``any`` permits each direct service on a new control
    target. A converted old agent at control has ``any`` on. An agent with
    no HA access has it off, and an old read agent loses it at a first
    control (TASK-248.2: no implicit ``any``)."""
    definition_now = (
        _def()
        if current is None
        else _def(tools__ha=_scope(current, entities=["light.kitchen"]))
    )
    asked = _access(
        "control",
        control={"entities": ["lock.front"]},
        services=["lock.lock", "lock.unlock"],
    )
    none = grants.parse_subset(
        _ha("control", control={"entities": ["lock.front"]}), asked
    )
    if current != "control":
        _, merged = grants.merge(asked, none, definition_now, 1, _view())
        services = merged.tools.ha.services
        assert services.empty
        assert not service_permitted(services, "lock", "lock")
        return
    with pytest.raises(RequestError) as err:
        grants.merge(asked, none, definition_now, 1, _view())
    assert err.value.code == "bad_request"
    assert "lock.lock" in err.value.message


@pytest.mark.parametrize("current", [None, "read"])
@pytest.mark.parametrize("allowed", [(), ("script.turn_on",)])
def test_a_refused_indirect_service_stays_closed(
    current: str | None, allowed: tuple[str, ...]
) -> None:
    """Review R1 on the model of TASK-248.2: ``any`` never permits
    script.turn_on, and an approval gives ``any`` only when the operator
    approves it. So a refusal of script.turn_on opens nothing."""
    definition_now = (
        _def()
        if current is None
        else _def(tools__ha=_scope(current, entities=["light.kitchen"]))
    )
    control = {"entities": ["lock.front"]}
    asked = _access("control", control=control, services=["script.turn_on"])
    subset = grants.parse_subset(
        _ha("control", control=control, services=list(allowed)), asked
    )
    _, merged = grants.merge(asked, subset, definition_now, 1, _view())
    services = merged.tools.ha.services
    assert services.allow == allowed
    assert service_permitted(services, "script", "turn_on") is bool(allowed)
    # No ``any``: off with no access, and off at the first control of the old
    # read agent.
    assert not service_permitted(services, "lock", "unlock")


def test_a_refused_service_never_opens_through_a_wildcard() -> None:
    """Advisor probe: ``lock.*`` in ``allow`` permits lock.unlock on each new
    lock. A subset that refuses lock.unlock and adds a lock fails."""
    current = _def(tools__ha=_scope("control", ["lock.*"], entities=["light.kitchen"]))
    asked = _access(control={"entities": ["lock.front"]}, services=["lock.unlock"])
    subset = grants.parse_subset({"control": {"entities": ["lock.front"]}}, asked)
    with pytest.raises(RequestError) as err:
        grants.merge(asked, subset, current, 1, _view())
    assert "lock.unlock" in err.value.message
    # Read only for the lock opens no control path.
    read = grants.parse_subset({"read": {"entities": ["lock.front"]}}, asked)
    _, merged = grants.merge(asked, read, current, 1, _view())
    assert not agent_scope(merged, snapshot()).control.contains("lock.front")


def test_a_refused_data_service_never_opens_on_a_new_read_target() -> None:
    """Advisor probe: a read agent with a lock. ``weather.get_forecasts`` is
    in ``READ_ALLOWLIST``, but the agent reads no weather entity. A subset
    that adds ``weather.home`` and refuses the service fails."""
    current = _def(tools__ha=_scope("read", entities=["lock.front"]))
    asked = _access(
        read={"entities": ["weather.home"]}, services=["weather.get_forecasts"]
    )
    subset = grants.parse_subset({"read": {"entities": ["weather.home"]}}, asked)
    with pytest.raises(RequestError) as err:
        grants.merge(asked, subset, current, 1, _view())
    assert "weather.get_forecasts" in err.value.message


@pytest.mark.parametrize(
    ("current", "asked", "subset", "name"),
    [
        # A refused entity in a domain that the subset allows for read.
        (
            {},
            _ha(read={"entities": ["lock.front"], "domains": ["lock"]}),
            _ha(read={"domains": ["lock"]}),
            "lock.front",
        ),
        (
            {"tools__ha": _scope("read", entities=["light.hall"])},
            _ha(read={"entities": ["lock.front"], "domains": ["lock"]}),
            _ha(read={"domains": ["lock"]}),
            "lock.front",
        ),
        # The same with a request of control.
        (
            {},
            _ha("control", control={"entities": ["lock.front"], "domains": ["lock"]}),
            _ha(read={"domains": ["lock"]}),
            "lock.front",
        ),
        # A first access makes an input readable. (An old output is a
        # control entity now, and readable before: TASK-248.1.)
        (
            {"inputs": {"entities": ["lock.front"], "devices": []}},
            _ha(read={"entities": ["lock.front", "script.morning"]}),
            _ha(read={"entities": ["script.morning"]}),
            "lock.front",
        ),
        # The same for an entity of a refused domain.
        (
            {"inputs": {"entities": ["lock.front"], "devices": []}},
            _ha(read={"entities": ["script.morning"], "domains": ["lock"]}),
            _ha(read={"entities": ["script.morning"]}),
            "lock.front",
        ),
        (
            {"inputs": {"entities": ["lock.front"], "devices": []}},
            _ha("control", control={"entities": ["light.hall"], "domains": ["lock"]}),
            _ha("control", control={"entities": ["light.hall"]}),
            "lock.front",
        ),
    ],
)
def test_an_approval_never_gives_read_access_to_a_refused_part(
    current: Any, asked: Any, subset: Any, name: str
) -> None:
    """Review R2."""
    definition_now = _def(**current)
    request = grants.parse_access(asked)
    granted = grants.parse_subset(subset, request)
    with pytest.raises(RequestError) as err:
        grants.merge(request, granted, definition_now, 1, _view())
    assert err.value.code == "bad_request"
    assert "read access" in err.value.message
    assert name in err.value.message
    # The full approval works.
    _, merged = grants.merge(request, request, definition_now, 1, _view())
    scope = agent_scope(merged, snapshot())
    assert scope.can_read
    assert scope.read.contains(name)


def test_the_card_marks_each_indirect_service() -> None:
    """Review L5: an exact indirect name runs with no target. The card names
    each one on its own line, also past the cut of the services line."""
    current = _def(tools__ha=_scope("control", entities=["light.kitchen"]))
    names = [f"light.s{i}" for i in range(6)]
    asked = _access(services=[*names, "homeassistant.restart", "script.morning"])
    grant, _ = grants.merge(asked, asked, current, 1, _view())
    assert grant.changes == (
        "Services: homeassistant.restart, light.s0, light.s1, light.s2, "
        "light.s3, and 3 more",
        "Indirect services: homeassistant.restart, script.morning (each can run "
        "with no target)",
    )
    asked = _access(services=["light.turn_on"])
    grant, _ = grants.merge(asked, asked, current, 1, _view())
    assert grant.changes == ("Services: light.turn_on",)


# ------------------------------------------------------------------ text


# ------------------------------------------------------------------ TASK-248.2


def test_an_old_stored_request_never_asks_for_more_than_its_parts() -> None:
    """A stored request of the old form, at the level control, with only a
    read entity. The old rise would control the whole read scope. The
    conversion keeps only the named parts, with no ``any``."""
    stored = {
        "level": "control",
        "read": {"entities": ["lock.front"], "domains": []},
        "control": {"entities": [], "domains": []},
        "services": [],
    }
    access = Access.from_json(stored)
    assert access == Access(grants.Targets(("lock.front",)))
    assert grants.normal_json(stored) == {
        "read": {"entities": ["lock.front"], "domains": []},
        "control": {"entities": [], "domains": []},
        "services": {"any": False, "allow": []},
    }
    assert grants.normal_json(None) is None
    current = _def(tools__ha=_scope("read", entities=["light.hall"], areas=["kitchen"]))
    _, merged = grants.merge(access, access, current, 1, _view())
    scope = agent_scope(merged, snapshot())
    assert scope.read.contains("lock.front")
    assert scope.control == NOTHING
    assert merged.tools.ha.services == current.tools.ha.services


def test_a_request_for_any_service() -> None:
    asked = _access(
        control={"entities": ["light.hall"]}, services={"any": True, "allow": []}
    )
    assert grants.title(asked) == (
        "HA access request: control 1 entity, call any service"
    )
    grant, merged = grants.merge(asked, asked, _def(), 1, _view())
    assert (grant.any_from, grant.any_to) == (False, True)
    assert grant.changes == (
        "Control: 1 entity",
        "Any service: on (each service that is not indirect)",
    )
    services = merged.tools.ha.services
    assert service_permitted(services, "light", "turn_on")
    # ``any`` never permits an indirect service.
    assert not service_permitted(services, "script", "turn_on")
    assert not service_permitted(services, "homeassistant", "turn_on")
    # The operator can refuse ``any`` and grant the control alone.
    subset = grants.parse_subset({"control": {"entities": ["light.hall"]}}, asked)
    grant, merged = grants.merge(asked, subset, _def(), 1, _view())
    assert not merged.tools.ha.services.any_
    rest = grants.not_granted(asked, subset)
    assert rest == Access(any_=True)
    note = grants.version_note("req-" + "b" * 32, asked, subset)
    assert note.endswith("Not granted: any service.")


@pytest.mark.parametrize("path", ["read", "control"])
def test_approval_cannot_override_an_exception(path: str) -> None:
    current = _def(tools__ha={path: {"except": {"entities": ["light.hall"]}}})
    asked = _access(path, **{path: {"entities": ["light.hall"]}})
    with pytest.raises(DefinitionInvalidError, match="cannot give access"):
        grants.merge(asked, asked, current, 1, _view())


@pytest.mark.parametrize("new", [{"entities": ["lock.front"]}, {"domains": ["lock"]}])
def test_a_refused_service_never_opens_a_new_part_at_control(new: Any) -> None:
    """The agent has control with ``any`` on. New control then comes with
    each direct service of its domain, so a subset that refuses such a
    service fails. A refused indirect service stays closed, and a refused
    service of another domain opens nothing new: no problem."""
    current = _def(tools__ha=_scope("control", entities=["light.kitchen"]))
    asked = _access(
        "control",
        control=new,
        services=["lock.lock", "light.turn_on", "script.turn_on"],
    )
    subset = grants.parse_subset(_ha("control", control=new), asked)
    with pytest.raises(RequestError) as err:
        grants.merge(asked, subset, current, 1, _view())
    assert err.value.code == "bad_request"
    assert "lock.lock" in err.value.message
    subset = grants.parse_subset(
        _ha("control", control=new, services=["lock.lock"]), asked
    )
    _, merged = grants.merge(asked, subset, current, 1, _view())
    services = merged.tools.ha.services
    assert not service_permitted(services, "script", "turn_on")
    assert "light.turn_on" not in services.allow


def test_a_subset_cannot_add_any() -> None:
    asked = _access(read={"entities": ["light.hall"]}, services=["light.turn_on"])
    subset = _ha(services={"any": True, "allow": ["light.turn_on"]})
    assert _code(grants.parse_subset, subset, asked) == "bad_request"
    asked = _access(
        read={"entities": ["light.hall"]}, services={"any": True, "allow": []}
    )
    assert grants.parse_subset(subset | {"services": {"any": True}}, asked).any_
    # An old subset with a level: the level goes.
    old = _ha("control", read={"entities": ["light.hall"]})
    assert grants.parse_subset(old, asked) == Access(grants.Targets(("light.hall",)))
