"""TASK-210.17: the pure rules of a harness request for HA scope
(design-machine section 5.10): the form, the held parts, the subset of
decision D8, the grant on the current definition and the version note."""

from __future__ import annotations

import json
from typing import Any

import pytest
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import DefinitionInvalidError
from hagent_app.machine import grants
from hagent_app.machine.grants import Access, HAView, RequestError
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
        (_ha(control={"entities": ["light.hall"]}), "request_not_allowed"),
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
    assert _code(grants.parse_request, body) == code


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
    assert _code(grants.parse_request, body) == code


# ------------------------------------------------------------------ held parts


def test_the_held_parts_go_and_the_level_follows() -> None:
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
    # light.hall is in control, so it is not in read again. An empty list
    # at control permits light.turn_on.
    assert left == _access(
        "control",
        read={"entities": ["climate.lounge"]},
        control={"entities": ["light.hall"]},
    )
    # Nothing to control is left: the request needs only read.
    asked = _access(
        "control",
        read={"entities": ["climate.lounge"]},
        control={"entities": ["light.kitchen"]},
    )
    left = grants.without_held(asked, current, snapshot())
    assert left is not None
    assert left.level == "read"
    held = _access("control", control={"entities": ["light.kitchen"]})
    assert grants.without_held(held, current, snapshot()) is None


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


@pytest.mark.parametrize(
    ("current", "asked"), [("control", "read"), ("read", "control")]
)
def test_a_read_domain_has_no_place_at_control(current: str, asked: str) -> None:
    access = _access(asked, read={"domains": ["sensor"]}, services=["light.turn_on"])
    definition_now = _def(tools__ha=_scope(current, entities=["light.hall"]))
    assert _code(grants.check_read_domains, access, definition_now) == (
        "request_not_allowed"
    )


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
    assert (grant.level_from, grant.level_to, grant.base_version) == ("none", "read", 3)
    ha = merged.tools.ha
    assert ha.read.entities == ("light.hall",)
    assert ha.read.domains == ("sensor",)
    # A first read access: any, as the old level read (TASK-248.1).
    assert (ha.services.any_, ha.services.allow) == (
        True,
        ("media_player.browse_media",),
    )
    assert agent_scope(merged, snapshot()).control == NOTHING


def test_a_read_entity_at_control_goes_into_the_inputs() -> None:
    current = _def(tools__ha=_scope("control", entities=["light.kitchen"]))
    asked = _access(read={"entities": ["lock.front"]})
    grant, merged = grants.merge(asked, asked, current, 1, _view())
    assert grant.inputs_add == ("lock.front",)
    scope = agent_scope(merged, snapshot())
    assert scope.read.contains("lock.front")
    assert not scope.control.contains("lock.front")


def test_a_control_grant_controls_only_the_granted_targets() -> None:
    """TASK-248.1: no level rise. The grant adds the granted targets to the
    control scope; the read scope stays read only."""
    current = _def(tools__ha=_scope("read", entities=["lock.front"], areas=["kitchen"]))
    asked = _access("control", control={"entities": ["light.hall"]})
    grant, merged = grants.merge(asked, asked, current, 1, _view())
    assert (grant.level_from, grant.level_to) == ("read", "control")
    assert grant.scope_add.entities == ("light.hall",)
    assert grant.newly_controllable == ()
    assert grant.services_unlimited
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
    assert grant.to_json()["newly_controllable_targets"] == {}
    assert grant.scope_add.entities == ("light.hall",)
    assert merged.tools.ha.read.all
    assert not merged.tools.ha.control.all


def test_a_service_grant_never_narrows_any() -> None:
    """TASK-248.1: ``any`` permits each service that is not indirect. An
    indirect service goes into ``allow`` and takes no other service away."""
    current = _def(tools__ha=_scope("control", entities=["light.hall"]))
    asked = _access("control", services=["light.turn_on", "script.morning"])
    left = grants.without_held(asked, current, snapshot())
    assert left == _access("control", services=["script.morning"])
    assert left is not None
    grant, merged = grants.merge(left, left, current, 1, _view())
    assert not grant.services_narrowed
    assert grant.services_to == ("script.morning",)
    services = merged.tools.ha.services
    assert service_permitted(services, "script", "morning")
    assert service_permitted(services, "light", "turn_off")
    # With no indirect service, the list stays empty.
    plain = _access("control", services=["light.turn_on"])
    assert grants.without_held(plain, current, snapshot()) is None


def test_a_read_list_limits_the_services_after_a_rise() -> None:
    current = _def(
        tools__ha=_scope("read", ["media_player.browse_media"], entities=["light.hall"])
    )
    asked = _access("control", control={"entities": ["light.kitchen"]})
    grant, merged = grants.merge(asked, asked, current, 1, _view())
    assert grant.level_to == "control"
    assert grant.services_to == ("media_player.browse_media",)
    # The first control follows the old rise: the list limits the services.
    assert not merged.tools.ha.services.any_
    assert not grant.services_unlimited


def test_a_grant_never_lowers_the_level() -> None:
    for level in ("control", "admin"):
        scope = {} if level == "admin" else {"entities": ["light.kitchen"]}
        current = _def(tools__ha=_scope(level, **scope))
        asked = _access(read={"entities": ["light.hall"]})
        grant, merged = grants.merge(asked, asked, current, 1, _view())
        assert grant.level_to == merged.tools.ha.access_level == level


def test_a_read_domain_fails_after_the_level_rose() -> None:
    current = _def(tools__ha=_scope("control", entities=["light.kitchen"]))
    asked = _access(read={"domains": ["sensor"], "entities": ["light.hall"]})
    with pytest.raises(DefinitionInvalidError):
        grants.merge(asked, asked, current, 1, _view())
    subset = grants.parse_subset(_ha(read={"entities": ["light.hall"]}), asked)
    assert grants.merge(asked, subset, current, 1, _view())[0].inputs_add == (
        "light.hall",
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
        (_ha(control={"entities": ["light.hall"]}), "control"),
    ],
)
def test_a_subset_must_be_a_part_of_the_request(subset: Any, name: str) -> None:
    with pytest.raises(RequestError) as err:
        grants.parse_subset(subset, ASKED)
    assert err.value.code == "bad_request"
    assert name in err.value.message


def test_a_subset_cannot_raise_the_level() -> None:
    asked = _access(read={"entities": ["light.hall"]}, services=["light.turn_on"])
    subset = _ha("control", services=["light.turn_on"])
    assert _code(grants.parse_subset, subset, asked) == "bad_request"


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
    assert grant.scope_add.entities == ("light.hall",)


@pytest.mark.parametrize("current", [None, "read", "control"])
def test_a_refused_service_never_opens_all_services(current: str | None) -> None:
    """Review B2: an empty list at control permits each direct service."""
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
    with pytest.raises(RequestError) as err:
        grants.merge(asked, none, definition_now, 1, _view())
    assert err.value.code == "bad_request"
    assert "lock.lock" in err.value.message


@pytest.mark.parametrize("current", [None, "read"])
@pytest.mark.parametrize("allowed", [(), ("script.turn_on",)])
def test_a_refused_indirect_service_never_opens_the_direct_services(
    current: str | None, allowed: tuple[str, ...]
) -> None:
    """Review R1: the empty list does not permit script.turn_on, but it
    permits each direct service."""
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
    if not allowed:
        with pytest.raises(RequestError) as err:
            grants.merge(asked, subset, definition_now, 1, _view())
        assert err.value.code == "bad_request"
        assert "script.turn_on" in err.value.message
        return
    _, merged = grants.merge(asked, subset, definition_now, 1, _view())
    assert merged.tools.ha.services.allow == allowed
    assert not service_permitted(merged.tools.ha.services, "lock", "unlock")


@pytest.mark.parametrize("new", [{"entities": ["lock.front"]}, {"domains": ["lock"]}])
@pytest.mark.parametrize("allowed", [[], ["light.turn_on"]])
def test_a_refused_service_never_opens_a_new_part_at_control(
    new: Any, allowed: list[str]
) -> None:
    """The agent is at control with ``any``. The new part gets each direct
    service, so a refused service would still be callable, or the refused
    indirect service is left out while the new part gets each direct
    service. The app refuses such a subset."""
    current = _def(tools__ha=_scope("control", entities=["light.kitchen"]))
    asked = _access(
        "control", control=new, services=["light.turn_on", "script.turn_on"]
    )
    subset = grants.parse_subset(_ha("control", control=new, services=allowed), asked)
    with pytest.raises(RequestError) as err:
        grants.merge(asked, subset, current, 1, _view())
    assert err.value.code == "bad_request"
    # With only script.turn_on in the request, the same rule applies.
    asked = _access("control", control=new, services=["script.turn_on"])
    subset = grants.parse_subset(_ha("control", control=new), asked)
    with pytest.raises(RequestError) as err:
        grants.merge(asked, subset, current, 1, _view())
    assert "script.turn_on" in err.value.message
    # The full approval keeps any: no approval takes a service away
    # (TASK-248.1).
    grant, merged = grants.merge(asked, asked, current, 1, _view())
    assert grant.services_unlimited
    assert service_permitted(merged.tools.ha.services, "lock", "unlock")
    assert service_permitted(merged.tools.ha.services, "script", "turn_on")


def test_a_refused_service_without_new_control_is_no_problem() -> None:
    """The agent is at control with an empty list, and the subset adds only
    read access. The control of the agent does not change."""
    current = _def(tools__ha=_scope("control", entities=["light.kitchen"]))
    asked = _access(
        "control", control={"entities": ["lock.front"]}, services=["script.turn_on"]
    )
    subset = grants.parse_subset(_ha(read={"entities": ["lock.front"]}), asked)
    grant, merged = grants.merge(asked, subset, current, 1, _view())
    assert grant.inputs_add == ("lock.front",)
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
    assert not grant.services_unlimited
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
    assert grant.scope_add.entities == ("light.hall",)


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
        assert grant.newly_controllable == ()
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
    grant, _ = grants.merge(asked, subset, current, 1, _view())
    assert grant.newly_controllable == ()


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
    assert not grant.services_unlimited
    assert merged.tools.ha.services.allow == ("lock.lock",)
    assert not service_permitted(merged.tools.ha.services, "lock", "unlock")
    # With the level read, the agent can call neither service.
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


def test_a_rise_with_an_empty_list_says_so() -> None:
    asked = _access("control", control={"entities": ["light.hall"]})
    read = _scope("read", entities=["light.kitchen"])
    control = _scope("control", entities=["light.kitchen"])
    listed = _scope("read", ["media_player.browse_media"], entities=["light.kitchen"])
    for current, unlimited in (
        (_def(), True),
        (_def(tools__ha=read), True),
        # New control next to any (TASK-248.1).
        (_def(tools__ha=control), True),
        (_def(tools__ha=listed), False),
    ):
        grant, _ = grants.merge(asked, asked, current, 1, _view())
        assert grant.services_unlimited is unlimited
        assert grant.to_json()["services_unlimited"] is unlimited


def test_not_granted_is_the_rest() -> None:
    granted = grants.parse_subset(
        _ha(read={"entities": ["light.hall", "sensor.lounge_temp"]}), ASKED
    )
    rest = grants.not_granted(ASKED, granted)
    assert rest.to_json() == {
        "level": "control",
        "read": {"entities": [], "domains": []},
        "control": {
            "entities": ["light.hall", "light.kitchen"],
            "domains": ["switch"],
        },
        "services": ["light.turn_on", "switch.turn_on"],
    }
    whole = grants.not_granted(ASKED, ASKED)
    assert not whole
    assert whole.level is None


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
        f"Harness request {ident}, approved. Granted: control level, "
        "sensor.lounge_temp, light.hall, light.kitchen, switch.*, light.turn_on, "
        "switch.turn_on."
    )
    granted = grants.parse_subset(_ha(read={"entities": ["light.hall"]}), ASKED)
    assert grants.version_note(ident, ASKED, granted) == (
        f"Harness request {ident}, partly approved. Granted: light.hall (read "
        "only). Not granted: control level, sensor.lounge_temp, light.hall "
        "(control), light.kitchen, switch.*, light.turn_on, switch.turn_on."
    )


def test_a_long_version_note_is_cut() -> None:
    asked = _access(read={"entities": [f"sensor.room_{i:03}" for i in range(200)]})
    note = grants.version_note("req-" + "a" * 32, asked, asked)
    assert 1900 < len(note) <= grants.MAX_VERSION_NOTE
    assert note.endswith(" more.")
