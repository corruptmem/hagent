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
from helpers.home import DEV_THERMO, ENTITIES, snapshot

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


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"kind": "budget", "reason": "x"}, "request_not_allowed"),
        ({"reason": "x"}, "bad_request"),
        ({"kind": "ha_scope", "reason": " ", "ha": {}}, "bad_request"),
        ({"kind": "ha_scope", "reason": "x" * 2001, "ha": {}}, "bad_request"),
        ([], "bad_request"),
    ],
)
def test_a_wrong_body_is_refused(body: Any, code: str) -> None:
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


def test_an_input_is_not_held_without_a_read_level() -> None:
    """At the level none, the agent cannot read its inputs over HA."""
    current = _def(inputs={"entities": ["light.hall"], "devices": []})
    asked = _access(read={"entities": ["light.hall"]})
    assert grants.without_held(asked, current, snapshot()) == asked
    _, merged = grants.merge(asked, asked, current, 1, _view())
    assert agent_scope(merged, snapshot()).can_read


def test_the_registry_may_be_stale_for_the_held_check() -> None:
    current = _def(tools__ha=_scope("read", areas=["kitchen"]))
    asked = _access(read={"entities": ["light.kitchen"]})
    assert grants.without_held(asked, current, None) == asked


def test_a_read_domain_next_to_control_has_a_place() -> None:
    """TASK-248.2: ``tools.ha.read.domains`` holds a read domain of an agent
    with control."""
    current = _def(tools__ha=_scope("control", entities=["light.hall"]))
    access = _access(read={"domains": ["sensor"]}, control={"entities": ["lock.front"]})
    assert grants.without_held(access, current, snapshot()) == access
    grant, merged = grants.merge(access, access, current, 1, _view())
    assert grant.read_add.domains == ("sensor",)
    scope = agent_scope(merged, snapshot())
    assert scope.read.contains("sensor.lounge_temp")
    assert not scope.control.contains("sensor.lounge_temp")
    assert scope.control.contains("lock.front")


def test_only_services_need_a_scope() -> None:
    access = _access("control", services=["light.turn_on"])
    assert _code(grants.check_needs_scope, access, _def()) == "request_not_allowed"
    current = _def(tools__ha=_scope("read", entities=["light.hall"]))
    grants.check_needs_scope(access, current)
    grants.check_needs_scope(_access(read={"entities": ["light.hall"]}), _def())


def test_a_note_with_a_lone_surrogate_is_refused() -> None:
    assert _code(grants.parse_note, "x\ud800") == "bad_request"
    assert grants.parse_note(" \U0001f600 ") == "\U0001f600"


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


def test_a_read_entity_at_control_goes_into_the_read_scope() -> None:
    current = _def(tools__ha=_scope("control", entities=["light.kitchen"]))
    asked = _access(read={"entities": ["lock.front"]})
    grant, merged = grants.merge(asked, asked, current, 1, _view())
    assert grant.read_add.entities == ("lock.front",)
    assert merged.tools.ha.read.entities == ("lock.front",)
    scope = agent_scope(merged, snapshot())
    assert scope.read.contains("lock.front")
    assert not scope.control.contains("lock.front")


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


def test_a_control_grant_next_to_a_read_scope_with_all() -> None:
    current = _def(tools__ha=_scope("read", all=True))
    asked = _access("control", control={"entities": ["light.hall"]})
    grant, merged = grants.merge(asked, asked, current, 1, _view())
    assert grant.control_add.entities == ("light.hall",)
    assert merged.tools.ha.read.all
    assert not merged.tools.ha.control.all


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


def test_a_first_control_keeps_the_services() -> None:
    current = _def(
        tools__ha=_scope("read", ["media_player.browse_media"], entities=["light.hall"])
    )
    asked = _access(control={"entities": ["light.kitchen"]})
    grant, merged = grants.merge(asked, asked, current, 1, _view())
    assert merged.tools.ha.services.allow == ("media_player.browse_media",)
    assert not merged.tools.ha.services.any_
    assert grant.changes[0] == "Control: 1 entity"
    assert grant.changes[1].startswith("Any service: off")
    # With no services at all, the card says that the control needs one.
    grant, merged = grants.merge(asked, asked, _def(), 1, _view())
    assert merged.tools.ha.services.empty
    assert grant.changes == (
        "Control: 1 entity",
        "No service: the agent cannot call a service on the new control targets",
    )


def test_a_grant_never_takes_access_away() -> None:
    for level in ("control", "admin"):
        scope = {} if level == "admin" else {"entities": ["light.kitchen"]}
        current = _def(tools__ha=_scope(level, **scope))
        asked = _access(read={"entities": ["light.hall"]})
        grant, merged = grants.merge(asked, asked, current, 1, _view())
        assert merged.tools.ha.access_level == level
        assert merged.tools.ha.services == current.tools.ha.services
    assert grant.changes == ("No change: the agent has admin access",)


def test_a_read_domain_and_entity_next_to_control() -> None:
    current = _def(tools__ha=_scope("control", entities=["light.kitchen"]))
    asked = _access(read={"domains": ["sensor"], "entities": ["light.hall"]})
    grant, merged = grants.merge(asked, asked, current, 1, _view())
    assert grant.read_add == grants.Targets(("light.hall",), ("sensor",))
    assert (merged.tools.ha.read.entities, merged.tools.ha.read.domains) == (
        ("light.hall",),
        ("sensor",),
    )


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


def test_a_refused_part_outside_the_result_is_no_problem() -> None:
    asked = _access(
        "control", control={"entities": ["light.hall"], "domains": ["lock", "light"]}
    )
    granted = grants.parse_subset(
        _ha("control", control={"entities": ["light.hall"]}), asked
    )
    current = _def(tools__ha=_scope("read", entities=["switch.kettle"]))
    _, merged = grants.merge(asked, granted, current, 1, _view())
    control = agent_scope(merged, snapshot()).control
    assert control.contains("light.hall")
    assert not control.contains("light.bedroom")
    assert not control.contains("lock.front")


def test_a_refused_part_that_the_agent_controlled_before_is_no_problem() -> None:
    """The operator gave the control by hand after the request. An approval
    takes nothing away."""
    asked = _access("control", control={"entities": ["light.hall", "lock.front"]})
    granted = grants.parse_subset(
        _ha("control", control={"entities": ["light.hall"]}), asked
    )
    current = _def(tools__ha=_scope("control", entities=["lock.front"]))
    grant, _ = grants.merge(asked, granted, current, 1, _view())
    assert grant.control_add.entities == ("light.hall",)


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


def test_a_refused_service_next_to_old_access_is_no_problem() -> None:
    """The agent controls a light with ``any``. A subset that adds only a
    read entity of another domain opens no refused service."""
    current = _def(tools__ha=_scope("control", entities=["light.kitchen"]))
    asked = _access(
        read={"entities": ["sensor.lounge_temp"]}, services=["light.turn_off"]
    )
    subset = grants.parse_subset({"read": {"entities": ["sensor.lounge_temp"]}}, asked)
    grant, _ = grants.merge(asked, subset, current, 1, _view())
    assert grant.read_add.entities == ("sensor.lounge_temp",)


def test_a_refused_service_without_new_control_is_no_problem() -> None:
    """The agent is at control with an empty list, and the subset adds only
    read access. The control of the agent does not change."""
    current = _def(tools__ha=_scope("control", entities=["light.kitchen"]))
    asked = _access(
        "control", control={"entities": ["lock.front"]}, services=["script.turn_on"]
    )
    subset = grants.parse_subset(_ha(read={"entities": ["lock.front"]}), asked)
    grant, merged = grants.merge(asked, subset, current, 1, _view())
    assert grant.read_add.entities == ("lock.front",)
    assert agent_scope(merged, snapshot()).control == (
        agent_scope(current, snapshot()).control
    )


def test_an_output_of_an_indirect_domain_is_not_held_for_control() -> None:
    current = _def(
        tools__ha=_scope("read", entities=["light.kitchen"]),
        outputs=["script.morning", "light.hall"],
    )
    asked = _access(
        "control",
        control={"entities": ["light.hall", "script.morning"]},
        services=["script.turn_on"],
    )
    for registry in (snapshot(), None):
        left = grants.without_held(asked, current, registry)
        # The agent controls light.hall already, as an output.
        assert left == _access(
            "control",
            control={"entities": ["script.morning"]},
            services=["script.turn_on"],
        )
    assert left is not None
    _, merged = grants.merge(left, left, current, 1, _view())
    assert agent_scope(merged, snapshot()).control.contains("script.morning")
    assert grants.without_held(asked, merged, snapshot()) is None


def test_one_refused_service_next_to_an_allowed_one_is_no_problem() -> None:
    """The list has an entry, so it limits the agent."""
    control = {"entities": ["lock.front"]}
    asked = _access(
        "control", control=control, services=["lock.lock", "script.turn_on"]
    )
    subset = grants.parse_subset(
        _ha("control", control=control, services=["lock.lock"]), asked
    )
    grant, merged = grants.merge(asked, subset, _def(), 1, _view())
    assert not grant.any_to
    assert merged.tools.ha.services.allow == ("lock.lock",)
    assert not merged.tools.ha.services.any_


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


def test_a_refused_part_that_the_agent_read_before_is_no_problem() -> None:
    """The operator gave the read access by hand after the request."""
    asked = _access(read={"entities": ["light.hall", "lock.front"]})
    granted = grants.parse_subset(_ha(read={"entities": ["light.hall"]}), asked)
    current = _def(tools__ha=_scope("read", entities=["lock.front"]))
    grant, _ = grants.merge(asked, granted, current, 1, _view())
    assert grant.read_add.entities == ("light.hall",)


def test_a_single_entity_of_a_refused_domain_is_no_problem() -> None:
    asked = _access(read={"entities": ["light.hall"], "domains": ["light"]})
    granted = grants.parse_subset(_ha(read={"entities": ["light.hall"]}), asked)
    _, merged = grants.merge(asked, granted, _def(), 1, _view())
    read = agent_scope(merged, snapshot()).read
    assert read.contains("light.hall")
    assert not read.contains("light.bedroom")


def test_an_output_of_an_indirect_domain_is_not_controlled_before() -> None:
    """Review R3: the outputs never permitted an indirect service, so an old
    output of the script domain converts to a read entity (TASK-248.1). A
    partial grant without it never controls it."""
    current = _def(
        tools__ha=_scope("read", entities=["script.morning"]),
        outputs=["script.morning"],
    )
    assert current.tools.ha.control.empty
    for script in ({"domains": ["script"]}, {"entities": ["script.morning"]}):
        control = {"entities": ["lock.front"]}
        both = {**script, "entities": ["lock.front", *script.get("entities", [])]}
        asked = _access("control", control=both, services=["script.turn_on"])
        subset = grants.parse_subset(
            _ha("control", control=control, services=["script.turn_on"]), asked
        )
        _, merged = grants.merge(asked, subset, current, 1, _view())
        assert not agent_scope(merged, snapshot()).control.contains("script.morning")
        grant, merged = grants.merge(asked, asked, current, 1, _view())
        assert "script.morning" not in grant.read_add.entities
        assert agent_scope(merged, snapshot()).control.contains("script.morning")


def test_an_output_of_a_direct_domain_counts_as_controlled_before() -> None:
    current = _def(
        tools__ha=_scope("read", entities=["light.hall"]), outputs=["light.hall"]
    )
    asked = _access(
        "control", control={"entities": ["lock.front"], "domains": ["light"]}
    )
    subset = grants.parse_subset(
        _ha("control", control={"entities": ["lock.front"]}), asked
    )
    grant, merged = grants.merge(asked, subset, current, 1, _view())
    assert grant.control_add == grants.Targets(("lock.front",))
    assert agent_scope(merged, snapshot()).control.contains("light.hall")


def test_a_refused_service_stays_out_of_a_list_with_entries() -> None:
    asked = _access(
        "control",
        control={"entities": ["lock.front"]},
        services=["lock.lock", "lock.unlock"],
    )
    one = grants.parse_subset(
        _ha("control", control={"entities": ["lock.front"]}, services=["lock.lock"]),
        asked,
    )
    grant, merged = grants.merge(asked, one, _def(), 1, _view())
    assert not grant.any_to
    assert merged.tools.ha.services.allow == ("lock.lock",)
    assert not service_permitted(merged.tools.ha.services, "lock", "unlock")
    # With read only, the agent can call neither service.
    low = grants.parse_subset(_ha(read={"entities": ["lock.front"]}), asked)
    _, merged = grants.merge(asked, low, _def(), 1, _view())
    ha = merged.tools.ha
    assert (ha.access_level, ha.services.allow) == ("read", ())


def test_a_refused_service_of_the_read_path() -> None:
    """At read, the agent can always call the data-only services."""
    asked = _access(
        read={"entities": ["weather.home"]}, services=["weather.get_forecasts"]
    )
    subset = grants.parse_subset(_ha(read={"entities": ["weather.home"]}), asked)
    assert _code(grants.merge, asked, subset, _def(), 1, _view()) == "bad_request"


def test_the_card_says_which_services_new_control_gets() -> None:
    asked = _access("control", control={"entities": ["light.hall"]})
    read = _scope("read", entities=["light.kitchen"])
    control = _scope("control", entities=["light.kitchen"])
    listed = _scope("read", ["media_player.browse_media"], entities=["light.kitchen"])
    for current, starts in (
        (_def(), ("No service: ",)),
        (_def(tools__ha=read), ("No service: ", "Read data services: ")),
        (_def(tools__ha=control), ("Any service stays on: ",)),
        (_def(tools__ha=listed), ("Any service: off ", "Read data services: ")),
    ):
        grant, _ = grants.merge(asked, asked, current, 1, _view())
        for start in starts:
            assert any(line.startswith(start) for line in grant.changes), start
        closes = any(line.startswith("Read data") for line in grant.changes)
        assert closes is ("Read data services: " in starts)
        assert grant.to_json()["changes"] == list(grant.changes)
        assert "level" not in json.dumps(grant.to_json())


def test_a_first_control_with_any_says_that_any_now_counts() -> None:
    """Review N2: an old read agent has ``any`` with no effect. The
    operator approves ``any`` with a first control: the line says that
    ``any`` counts only now."""
    current = _def(tools__ha=_scope("read", entities=["light.kitchen"]))
    asked = grants.parse_access(
        {
            "control": {"entities": ["light.hall"]},
            "services": {"any": True, "allow": []},
        }
    )
    grant, _ = grants.merge(asked, asked, current, 1, _view())
    assert (grant.any_from, grant.any_to) == (True, True)
    assert grant.changes == (
        "Control: 1 entity",
        "Any service: on (now counts for the new control targets: the agent "
        "can call each service that is not indirect on them)",
    )


def test_the_card_names_a_new_target_with_no_service() -> None:
    """Review N2: ``allow`` names no service of the domain of a new
    control target, and ``any`` is off."""
    current = _def(
        tools__ha=_scope("control", ["light.turn_on"], entities=["light.kitchen"])
    )
    asked = _access(control={"entities": ["lock.front", "light.hall"]})
    grant, _ = grants.merge(asked, asked, current, 1, _view())
    assert grant.changes == (
        "Control: 2 entities",
        "No service on lock.front: the list names no service of its domain",
    )
    asked = _access(control={"entities": ["light.hall"]})
    grant, _ = grants.merge(asked, asked, current, 1, _view())
    assert grant.changes == ("Control: 1 entity",)
    # A domain target.
    asked = _access(control={"domains": ["lock"]})
    grant, _ = grants.merge(asked, asked, current, 1, _view())
    assert grant.changes[-1] == (
        "No service on lock.*: the list names no service of its domain"
    )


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


def test_a_first_ha_access_names_the_inputs() -> None:
    """Review L1: with no HA access, the inputs are not readable. The first
    access makes them readable, and the card says so."""
    current = _def(
        inputs__entities=["weather.home", "lock.front"], inputs__devices=[DEV_THERMO]
    )
    asked = _access(read={"entities": ["sensor.lounge_temp"]})
    grant, merged = grants.merge(asked, asked, current, 1, _view())
    assert grant.changes == (
        "Read: 1 entity",
        "Read: the 3 inputs become readable too",
    )
    assert agent_scope(merged, snapshot()).read.contains("weather.home")
    # An agent that can read already: no line.
    asked = _access(read={"entities": ["light.hall"]})
    grant, _ = grants.merge(asked, asked, merged, 2, _view())
    assert grant.changes == ("Read: 1 entity",)


def test_not_granted_is_the_rest() -> None:
    granted = grants.parse_subset(
        _ha(read={"entities": ["light.hall", "sensor.lounge_temp"]}), ASKED
    )
    rest = grants.not_granted(ASKED, granted)
    assert rest.to_json() == {
        "read": {"entities": [], "domains": []},
        "control": {
            "entities": ["light.hall", "light.kitchen"],
            "domains": ["switch"],
        },
        "services": {"any": False, "allow": ["light.turn_on", "switch.turn_on"]},
    }
    whole = grants.not_granted(ASKED, ASKED)
    assert not whole
    assert whole.to_json()["services"] == {"any": False, "allow": []}


# ------------------------------------------------------------------ text


def test_the_title_counts_and_names_nothing() -> None:
    assert grants.title(_access(read={"entities": ["light.hall"]})) == (
        "HA access request: read 1 entity"
    )
    assert grants.title(ASKED) == (
        "HA access request: read 1 entity, control 2 entities and 1 domain, "
        "call 2 services"
    )


def test_the_version_note_names_the_parts() -> None:
    ident = "req-" + "a" * 32
    assert grants.version_note(ident, ASKED, ASKED) == (
        f"Harness request {ident}, approved. Granted: "
        "sensor.lounge_temp, light.hall, light.kitchen, switch.*, light.turn_on, "
        "switch.turn_on."
    )
    granted = grants.parse_subset(_ha(read={"entities": ["light.hall"]}), ASKED)
    assert grants.version_note(ident, ASKED, granted) == (
        f"Harness request {ident}, partly approved. Granted: light.hall (read "
        "only). Not granted: sensor.lounge_temp, light.hall "
        "(control), light.kitchen, switch.*, light.turn_on, switch.turn_on."
    )


def test_a_long_version_note_is_cut() -> None:
    asked = _access(read={"entities": [f"sensor.room_{i:03}" for i in range(200)]})
    note = grants.version_note("req-" + "a" * 32, asked, asked)
    assert 1900 < len(note) <= grants.MAX_VERSION_NOTE
    assert note.endswith(" more.")


# ------------------------------------------------------------------ TASK-248.2


def test_an_old_body_and_a_new_body_give_the_same_access() -> None:
    """An old client sends ``level`` and a list of services. The level goes,
    and the list becomes ``allow``."""
    old = {
        "level": "control",
        "read": {"entities": ["sensor.lounge_temp"], "domains": []},
        "control": {"entities": ["light.hall"], "domains": []},
        "services": ["light.turn_on"],
    }
    new = {
        "read": {"entities": ["sensor.lounge_temp"]},
        "control": {"entities": ["light.hall"]},
        "services": {"any": False, "allow": ["light.turn_on"]},
    }
    body = {"kind": "ha_scope", "reason": "x"}
    assert parse_request(body | {"ha": old}) == parse_request(body | {"ha": new})
    # An old body with a read level and a control part works too now.
    old_read = old | {"level": "read"}
    assert parse_request(body | {"ha": old_read})[2].control.entities == ("light.hall",)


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


def test_many_services_are_cut_in_the_card() -> None:
    names = [f"light.s{i}" for i in range(7)]
    asked = _access(read={"entities": ["light.hall"]}, services=names)
    grant, _ = grants.merge(asked, asked, _def(), 1, _view())
    assert grant.changes[-1] == (
        "Services: light.s0, light.s1, light.s2, light.s3, light.s4, and 2 more"
    )


def test_a_read_grant_keeps_any_of_a_read_agent() -> None:
    """Only a first control drops ``any``. A read grant changes nothing
    else."""
    current = _def(tools__ha=_scope("read", entities=["light.kitchen"]))
    assert current.tools.ha.services.any_
    asked = _access(read={"entities": ["light.hall"]})
    grant, merged = grants.merge(asked, asked, current, 1, _view())
    assert merged.tools.ha.services == current.tools.ha.services
    assert grant.changes == ("Read: 1 entity",)


def test_approved_domain_keeps_exceptions() -> None:
    current = _def(tools__ha={"control": {"except": {"entities": ["light.hall"]}}})
    asked = _access(control={"domains": ["light"]})
    _, merged = grants.merge(asked, asked, current, 1, _view())
    scope = agent_scope(merged, snapshot())
    assert scope.control.contains("light.lounge")
    assert not scope.control.contains("light.hall")
    assert not scope.read.contains("light.hall")


@pytest.mark.parametrize("path", ["read", "control"])
def test_approval_cannot_override_an_exception(path: str) -> None:
    current = _def(tools__ha={path: {"except": {"entities": ["light.hall"]}}})
    asked = _access(path, **{path: {"entities": ["light.hall"]}})
    with pytest.raises(DefinitionInvalidError, match="cannot give access"):
        grants.merge(asked, asked, current, 1, _view())
