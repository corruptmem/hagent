"""Tests of the shadow overlay (TASK-79, design-code-first 16).

A shadow agent reads its own would-be writes. The tests prove the
acceptance criteria:

- AC1: ``ha.get_state`` (one entity and a list) shows the would-be value
  and marks it. ``ha.find_entities`` does the same.
- AC2: the service map sets the state or the attribute; another service
  keeps the live value and says so.
- AC3: the ``latest`` map of the invocation data uses the same overlay.
- AC4: a live agent and another shadow agent never see the overlay.
- AC5: a change to live ends the overlay; the first live run reads HA.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.definition import AgentDefinition
from hagent_app.agents.models import Agent
from hagent_app.code.calls import CodeCalls
from hagent_app.ha.state_cache import State
from hagent_app.router.models import InvocationRequest
from hagent_app.tools.base import ToolContext
from hagent_app.tools.shadow import (
    ShadowLog,
    ShadowQuery,
    overlay_writes,
    shadow_since,
)
from hagent_app.tools.shadow_overlay import (
    REFUSED_KEPT_NOTE,
    REFUSED_NOTE,
    SERVICE_EFFECTS,
    UNMAPPED_NOTE,
    Effect,
    OverlayEntry,
    WouldBeWrite,
    build,
)
from helpers.code import Rig, make_rig
from helpers.tools import Harness, harness

FLOW = "input_number.flow"
THERMO = "climate.lounge"
LIGHT = "light.kitchen"
LEVEL = "number.kitchen_level"
KETTLE = "switch.kettle"
ENTITIES = [FLOW, THERMO, LIGHT, LEVEL, KETTLE]
CONTROL = {"level": "control", "scope": {"entities": ENTITIES}}
FLOW_ATTRIBUTES = {"min": 20, "max": 80, "step": 1, "friendly_name": "Flow"}


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        value.agents._code_agents = lambda: True
        await value.ha.set_state(FLOW, "65.0", FLOW_ATTRIBUTES)
        await value.ha.set_state(THERMO, "heat", {"temperature": 21.0})
        await value.ha.set_state(LIGHT, "off")
        await _wait_for(value, FLOW, "65.0")
        await _wait_for(value, LIGHT, "off")
        await _wait_for(value, THERMO, "heat")
        yield value


@pytest.fixture
async def hr(tmp_path: Path) -> AsyncIterator[tuple[Harness, Rig]]:
    """The tool harness and a rig of real workers on its database."""
    (tmp_path / "h").mkdir()
    (tmp_path / "rig").mkdir()
    async with harness(tmp_path / "h") as value:
        value.agents._code_agents = lambda: True
        await value.ha.set_state(FLOW, "65.0", FLOW_ATTRIBUTES)
        await _wait_for(value, FLOW, "65.0")
        rig = await make_rig(
            tmp_path / "rig", db=value.db, client=True, executor=lambda: value.executor
        )
        try:
            yield value, rig
        finally:
            await rig.close()


async def _wait_for(h: Harness, entity_id: str, state: str) -> None:
    from helpers.wait import wait_until  # noqa: PLC0415

    def seen() -> bool:
        found = h.states.get(entity_id)
        return found is not None and found.state == state

    await wait_until(seen)


def _calls(
    h: Harness, agent: Agent, *, shadow: bool = True, dry_run: bool = False
) -> CodeCalls:
    return CodeCalls(
        h.executor.for_code(),
        agent,
        "inv-overlay",
        "event",
        shadow=shadow,
        dry_run=dry_run,
    )


async def _shadow_agent(h: Harness, name: str = "Shadow") -> Agent:
    return await h.agent(name=name, kind="code", mode="shadow", tools__ha=CONTROL)


async def _set_mode(h: Harness, agent: Agent, mode: str) -> Agent:
    data = agent.definition.to_data()
    data["mode"] = mode
    return await h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))


async def _write(
    h: Harness, agent: Agent, domain: str, service: str, entity: str, **data: Any
) -> None:
    args: dict[str, Any] = {
        "domain": domain,
        "service": service,
        "target": {"entity_id": entity},
    }
    if data:
        args["data"] = data
    result = await _calls(h, agent).run("ha.call_service", args)
    assert result.ok, result.error
    assert result.data["shadow"] is True


async def _read(
    h: Harness, agent: Agent, entity: str | list[str], **options: Any
) -> Any:
    result = await _calls(h, agent, shadow=agent.definition.mode == "shadow").run(
        "ha.get_state", {"entity_id": entity, **options}
    )
    assert result.ok, result.error
    return result.data


# ------------------------------------------------------------ AC1: reads


async def test_get_state_shows_the_would_be_value(h: Harness) -> None:
    agent = await _shadow_agent(h)
    await _write(h, agent, "input_number", "set_value", FLOW, value=62)
    assert h.ha.commands_of("call_service") == []
    state = await _read(h, agent, FLOW)
    assert state["state"] == "62.0"
    marker = state["shadow"]
    assert marker["applied"] is True
    assert marker["state"] is True
    assert marker["service"] == "input_number.set_value"
    assert marker["live"]["state"] == "65.0"
    assert state["last_changed"] == marker["at"]
    assert state["last_updated"] == marker["at"]
    # The would-be write is also a report (TASK-141).
    assert state["last_reported"] == marker["at"]
    # The live attributes stay.
    assert state["attributes"]["step"] == 1
    # The real HA value did not change.
    live = h.states.get(FLOW)
    assert live is not None
    assert live.state == "65.0"


async def test_each_new_run_reads_the_last_would_be_value(h: Harness) -> None:
    """The control loop of the agent: each step starts from its own value."""
    agent = await _shadow_agent(h)
    for value in (62, 59, 56):
        before = await _read(h, agent, FLOW)
        step = float(before["state"]) - 3
        assert step == value
        await _write(h, agent, "input_number", "set_value", FLOW, value=step)
    assert (await _read(h, agent, FLOW))["state"] == "56.0"


async def test_the_marker_stays_without_attributes_and_times(h: Harness) -> None:
    agent = await _shadow_agent(h)
    await _write(h, agent, "input_number", "set_value", FLOW, value=62)
    state = await _read(h, agent, FLOW, attributes=False, times=False)
    assert state["state"] == "62.0"
    assert state["shadow"]["applied"] is True
    assert "attributes" not in state
    assert "last_changed" not in state


async def test_bulk_get_state_shows_the_overlay(h: Harness) -> None:
    agent = await _shadow_agent(h)
    await _write(h, agent, "input_number", "set_value", FLOW, value=62)
    await _write(h, agent, "climate", "set_temperature", THERMO, temperature=19.5)
    data = await _read(h, agent, [FLOW, THERMO, LIGHT], attributes=["temperature"])
    flow, thermo, light = data["states"]
    assert flow["state"] == "62.0"
    assert flow["shadow"]["applied"] is True
    assert thermo["state"] == "heat"
    assert thermo["attributes"] == {"temperature": 19.5}
    assert thermo["shadow"]["state"] is False
    assert thermo["shadow"]["attributes"] == ["temperature"]
    assert thermo["shadow"]["live"]["attributes"] == {"temperature": 21.0}
    # An entity with no would-be write has no marker.
    assert light["state"] == "off"
    assert "shadow" not in light


async def test_find_entities_shows_the_overlay(h: Harness) -> None:
    agent = await _shadow_agent(h)
    await _write(h, agent, "light", "turn_on", LIGHT)
    result = await _calls(h, agent).run(
        "ha.find_entities", {"domain": "light", "limit": 200}
    )
    assert result.ok, result.error
    [found] = [e for e in result.data if e["entity_id"] == LIGHT]
    assert found["state"] == "on"
    assert found["shadow"]["applied"] is True
    assert found["shadow"]["live"]["state"] == "off"


async def test_a_relative_write_keeps_its_value_after_a_live_change(
    h: Harness,
) -> None:
    """S1: the app resolves a relative service when it records the write.
    A later real HA change does not move the overlay value."""
    agent = await _shadow_agent(h)
    await _write(h, agent, "input_number", "increment", FLOW)
    assert (await _read(h, agent, FLOW))["state"] == "66.0"
    await h.ha.set_state(FLOW, "62.0", FLOW_ATTRIBUTES)
    await _wait_for(h, FLOW, "62.0")
    state = await _read(h, agent, FLOW)
    assert state["state"] == "66.0"
    assert state["shadow"]["live"]["state"] == "62.0"
    # The next relative write steps from the overlay value.
    await _write(h, agent, "input_number", "increment", FLOW)
    assert (await _read(h, agent, FLOW))["state"] == "67.0"
    [row, _] = await ShadowLog(h.db).list(ShadowQuery(agent.id))
    assert row["value"] == {"resolved": {FLOW: {"state": "67.0", "attributes": {}}}}


async def test_a_toggle_does_not_flip_with_the_live_value(h: Harness) -> None:
    agent = await _shadow_agent(h)
    await _write(h, agent, "light", "toggle", LIGHT)
    assert (await _read(h, agent, LIGHT))["state"] == "on"
    for live in ("on", "off", "on"):
        await h.ha.set_state(LIGHT, live)
        await _wait_for(h, LIGHT, live)
        state = await _read(h, agent, LIGHT)
        assert state["state"] == "on"
        assert state["shadow"]["live"]["state"] == live


async def test_the_overlay_value_stays_after_a_real_change(h: Harness) -> None:
    """S2: a real HA change after a would-be write does not end the
    overlay. The key ``live`` of the marker shows the real value."""
    agent = await _shadow_agent(h)
    await _write(h, agent, "input_number", "set_value", FLOW, value=62)
    await h.ha.set_state(FLOW, "70.0", FLOW_ATTRIBUTES)
    await _wait_for(h, FLOW, "70.0")
    state = await _read(h, agent, FLOW)
    assert state["state"] == "62.0"
    assert state["shadow"]["applied"] is True
    assert state["shadow"]["live"]["state"] == "70.0"


def test_a_stored_effect_wins_over_the_service_map() -> None:
    states = _view(FLOW, "62.0", {"step": 1})
    stored = Effect(state="66.0")
    writes = [
        WouldBeWrite(AT, "input_number.increment", (FLOW,), {}, resolved={FLOW: stored})
    ]
    assert build(states, writes).entries[FLOW].state == "66.0"
    # A row of an older version has no stored effect: the map resolves it.
    old = [WouldBeWrite(AT, "input_number.increment", (FLOW,), {})]
    assert build(states, old).entries[FLOW].state == "63.0"
    # A stored "no effect" shows the live value.
    none = [WouldBeWrite(AT, "light.toggle", (LIGHT,), {}, resolved={LIGHT: None})]
    assert build(_view(LIGHT, "off", {}), none).entries[LIGHT].applied is False


@pytest.mark.parametrize(
    ("service", "entity", "live", "attributes", "data"),
    [
        ("input_number.set_value", FLOW, "65.0", FLOW_ATTRIBUTES, {"value": 81}),
        ("input_number.set_value", FLOW, "65.0", FLOW_ATTRIBUTES, {"value": 19}),
        (
            "input_select.select_option",
            "input_select.m",
            "eco",
            {"options": ["eco", "boost"]},
            {"option": "x"},
        ),
    ],
)
def test_a_value_that_ha_would_refuse_keeps_the_live_value(
    service: str,
    entity: str,
    live: str,
    attributes: dict[str, Any],
    data: dict[str, Any],
) -> None:
    """N3: HA refuses a value out of range or an unknown option."""
    states = _view(entity, live, attributes)
    entry = build(states, [WouldBeWrite(AT, service, (entity,), data)]).entries[entity]
    assert entry.applied is False
    marked = entry.apply({"state": live, "attributes": dict(attributes)})
    assert marked["state"] == live
    assert marked["shadow"]["note"] == REFUSED_NOTE


async def test_a_refused_write_keeps_the_earlier_overlay_value(h: Harness) -> None:
    """N3: HA keeps its value when it refuses a call. The overlay does the
    same, and the next relative write steps from that value."""
    agent = await _shadow_agent(h)
    await _write(h, agent, "input_number", "set_value", FLOW, value=62)
    await _write(h, agent, "input_number", "set_value", FLOW, value=15)
    state = await _read(h, agent, FLOW)
    assert state["state"] == "62.0"
    marker = state["shadow"]
    assert marker["applied"] is True
    assert marker["refused"] is True
    assert marker["note"] == REFUSED_KEPT_NOTE
    assert marker["live"]["state"] == "65.0"
    await _write(h, agent, "input_number", "decrement", FLOW)
    state = await _read(h, agent, FLOW)
    assert state["state"] == "61.0"
    assert "refused" not in state["shadow"]


async def test_a_resolve_fault_still_records_the_write(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hagent_app.tools.executor as executor_module  # noqa: PLC0415

    async def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError

    monkeypatch.setattr(executor_module, "resolve_entries", broken)
    agent = await _shadow_agent(h)
    await _write(h, agent, "input_number", "increment", FLOW)
    [row] = await ShadowLog(h.db).list(ShadowQuery(agent.id))
    assert row["value"] is None
    # The read resolves the row from the live value.
    assert (await _read(h, agent, FLOW))["state"] == "66.0"


def test_a_climate_temperature_is_a_float() -> None:
    """N4: HA keeps a temperature as a float."""
    states = _view(THERMO, "heat", {"temperature": 21.0})
    data = {"temperature": "19.5", "target_temp_low": 17}
    writes = [WouldBeWrite(AT, "climate.set_temperature", (THERMO,), data)]
    entry = build(states, writes).entries[THERMO]
    assert entry.attributes == {"temperature": 19.5, "target_temp_low": 17.0}
    assert all(isinstance(v, float) for v in entry.attributes.values())


# ------------------------------------------------------------ AC2: services


async def test_an_unmapped_service_keeps_the_live_value(h: Harness) -> None:
    agent = await _shadow_agent(h)
    await _write(h, agent, "number", "set_value", LEVEL, value=4)
    state = await _read(h, agent, LEVEL)
    assert state["state"] == "off"
    assert state["shadow"] == {
        "at": state["shadow"]["at"],
        "service": "number.set_value",
        "applied": False,
        "note": UNMAPPED_NOTE,
    }


@dataclass
class _States:
    """A state view for the unit tests of the service map."""

    states: dict[str, State] = field(default_factory=dict)

    def get(self, entity_id: str) -> State | None:
        return self.states.get(entity_id)

    def __iter__(self) -> Iterator[State]:
        return iter(self.states.values())

    @property
    def ready(self) -> bool:
        return True

    @property
    def stale(self) -> bool:
        return False


def _view(entity_id: str, state: str, attributes: Mapping[str, Any]) -> _States:
    at = datetime(2026, 11, 30, tzinfo=UTC)
    return _States(
        {
            entity_id: State(
                entity_id=entity_id,
                state=state,
                attributes=dict(attributes),
                last_changed=at,
                last_updated=at,
                context={},
                last_reported=at,
            )
        }
    )


AT = datetime(2026, 11, 30, 12, tzinfo=UTC)
OPTIONS = {"options": ["eco", "comfort", "boost"]}

# (service, entity, live state, live attributes, data, state, attributes)
MAP_CASES: list[tuple[str, str, str, dict[str, Any], dict[str, Any], Any, Any]] = [
    ("input_number.set_value", FLOW, "65.0", {}, {"value": 62}, "62.0", {}),
    ("input_number.increment", FLOW, "65.0", {"step": 2}, {}, "67.0", {}),
    ("input_number.decrement", FLOW, "65.0", {"step": 2}, {}, "63.0", {}),
    (
        "input_select.select_option",
        "input_select.m",
        "eco",
        OPTIONS,
        {"option": "boost"},
        "boost",
        {},
    ),
    ("input_select.select_first", "input_select.m", "boost", OPTIONS, {}, "eco", {}),
    ("input_select.select_last", "input_select.m", "eco", OPTIONS, {}, "boost", {}),
    ("input_select.select_next", "input_select.m", "boost", OPTIONS, {}, "eco", {}),
    (
        "input_select.select_previous",
        "input_select.m",
        "comfort",
        OPTIONS,
        {},
        "eco",
        {},
    ),
    ("input_text.set_value", "input_text.t", "a", {}, {"value": "b"}, "b", {}),
    ("input_boolean.turn_on", "input_boolean.g", "off", {}, {}, "on", {}),
    ("input_boolean.turn_off", "input_boolean.g", "on", {}, {}, "off", {}),
    ("input_boolean.toggle", "input_boolean.g", "on", {}, {}, "off", {}),
    ("switch.turn_on", KETTLE, "off", {}, {}, "on", {}),
    ("switch.turn_off", KETTLE, "on", {}, {}, "off", {}),
    ("light.turn_on", LIGHT, "off", {}, {}, "on", {}),
    ("light.turn_off", LIGHT, "on", {}, {}, "off", {}),
    ("fan.turn_on", "fan.f", "off", {}, {}, "on", {}),
    ("fan.turn_off", "fan.f", "on", {}, {}, "off", {}),
    (
        "climate.set_temperature",
        THERMO,
        "heat",
        {"temperature": 21},
        {"temperature": 19},
        None,
        {"temperature": 19},
    ),
    (
        "climate.set_temperature",
        THERMO,
        "off",
        {},
        {"temperature": 19, "hvac_mode": "heat"},
        "heat",
        {"temperature": 19},
    ),
    ("climate.set_hvac_mode", THERMO, "heat", {}, {"hvac_mode": "off"}, "off", {}),
]


@pytest.mark.parametrize("case", MAP_CASES, ids=lambda c: f"{c[0]}-{c[2]}")
def test_the_service_map(
    case: tuple[str, str, str, dict[str, Any], dict[str, Any], Any, Any],
) -> None:
    service, entity, live, attributes, data, state, set_attributes = case
    assert service in SERVICE_EFFECTS
    states = _view(entity, live, attributes)
    overlay = build(states, [WouldBeWrite(AT, service, (entity,), data)])
    entry = overlay.entries[entity]
    assert entry.applied is True
    assert entry.state == state
    assert entry.attributes == set_attributes


def test_the_writes_fold_in_order() -> None:
    """A toggle acts on the last would-be value; an attribute write keeps
    the state of an earlier write."""
    states = _view(THERMO, "off", {"temperature": 21})
    writes = [
        WouldBeWrite(AT, "climate.set_hvac_mode", (THERMO,), {"hvac_mode": "heat"}),
        WouldBeWrite(
            AT + timedelta(minutes=1),
            "climate.set_temperature",
            (THERMO,),
            {"temperature": 18},
        ),
    ]
    entry = build(states, writes).entries[THERMO]
    assert (entry.state, entry.attributes) == ("heat", {"temperature": 18})
    assert entry.at == AT + timedelta(minutes=1)
    light = _view(LIGHT, "off", {})
    twice = [
        WouldBeWrite(AT, "light.turn_on", (LIGHT,), {}),
        WouldBeWrite(AT, "light.toggle", (LIGHT,), {}),
    ]
    assert build(light, twice).entries[LIGHT].state == "off"


def test_an_unmapped_write_after_a_mapped_write_shows_the_live_value() -> None:
    states = _view(THERMO, "heat", {"temperature": 21})
    writes = [
        WouldBeWrite(AT, "climate.set_temperature", (THERMO,), {"temperature": 18}),
        WouldBeWrite(AT, "climate.set_preset_mode", (THERMO,), {"preset_mode": "x"}),
    ]
    entry = build(states, writes).entries[THERMO]
    assert entry.applied is False
    data = entry.apply({"state": "heat", "attributes": {"temperature": 21}})
    assert data["attributes"] == {"temperature": 21}
    assert data["shadow"]["note"] == UNMAPPED_NOTE


def test_another_domain_says_live_and_an_unknown_entity_gets_none() -> None:
    """A group of another domain keeps its live value, and the read says
    so. An entity that HA does not know has no overlay."""
    states = _view("group.lights", "off", {})
    writes = [WouldBeWrite(AT, "light.turn_on", ("group.lights", "light.gone"), {})]
    entries = build(states, writes).entries
    assert list(entries) == ["group.lights"]
    assert entries["group.lights"].applied is False


@pytest.mark.parametrize(
    ("service", "live", "state"),
    [
        ("homeassistant.turn_on", "off", "on"),
        ("homeassistant.turn_off", "on", "off"),
        ("homeassistant.toggle", "on", "off"),
    ],
)
def test_the_generic_switch_services_act_on_each_domain(
    service: str, live: str, state: str
) -> None:
    for entity in (KETTLE, LIGHT, "fan.f", "input_boolean.g"):
        entry = build(
            _view(entity, live, {}), [WouldBeWrite(AT, service, (entity,), {})]
        )
        assert entry.entries[entity].applied is True, entity
        assert entry.entries[entity].state == state, entity


def test_a_generic_service_on_another_domain_says_live() -> None:
    writes = [WouldBeWrite(AT, "homeassistant.turn_on", (THERMO,), {})]
    entry = build(_view(THERMO, "off", {}), writes).entries[THERMO]
    assert (entry.applied, entry.service) == (False, "homeassistant.turn_on")


async def test_writes_of_other_entities_do_not_push_out_an_old_write(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row limit applies after the entity filter."""
    import hagent_app.tools.shadow as shadow_module  # noqa: PLC0415

    monkeypatch.setattr(shadow_module, "MAX_ROWS", 3)
    agent = await _shadow_agent(h)
    await _write(h, agent, "input_number", "set_value", FLOW, value=62)
    for _ in range(5):
        await _write(h, agent, "light", "turn_on", LIGHT)
    assert (await _read(h, agent, FLOW))["state"] == "62.0"


def test_cut_arguments_keep_the_live_value() -> None:
    states = _view(FLOW, "65.0", {})
    writes = [WouldBeWrite(AT, "input_number.set_value", (FLOW,), {}, complete=False)]
    assert build(states, writes).entries[FLOW].applied is False


# ------------------------------------------------------------ AC3: context


LATEST_HANDLER = """
from hagent import ha
def handle(inv):
    state = ha.get_state(entity_id="input_number.flow")
    latest = inv["data"]["latest"]["input_number.flow"]
    change = inv["data"]["changes"][0]["new_state"]
    return {"log": {
        "read": state["state"],
        "latest": latest["state"],
        "marked": "shadow" in latest,
        "change": change["state"],
    }}
"""


def _event_data() -> dict[str, Any]:
    new = {"state": "65.0", "attributes": FLOW_ATTRIBUTES, "last_changed": "x"}
    return {
        "changes": [{"entity_id": FLOW, "new_state": new, "latest": True}],
        "latest": {FLOW: new},
    }


async def _rig_agent(h: Harness, rig: Rig, mode: str) -> Agent:
    agent = await rig.add_agent(mode=mode, tools={"ha": CONTROL, "self": True})
    rig.handler(agent, LATEST_HANDLER)
    return agent


async def test_the_invocation_context_uses_the_same_overlay(
    hr: tuple[Harness, Rig],
) -> None:
    h, rig = hr
    agent = await _rig_agent(h, rig, "shadow")
    await _write(h, agent, "input_number", "set_value", FLOW, value=62)
    outcome = await rig.invoke(agent, "inv-ctx", data=_event_data())
    assert outcome.ok, outcome.record
    # The read and the context agree. The event record stays real.
    assert outcome.record.log == {
        "read": "62.0",
        "latest": "62.0",
        "marked": True,
        "change": "65.0",
    }


async def test_the_first_live_run_reads_the_real_value(
    hr: tuple[Harness, Rig],
) -> None:
    """AC5: a change to live ends the overlay at once."""
    h, rig = hr
    agent = await _rig_agent(h, rig, "shadow")
    await _write(h, agent, "input_number", "set_value", FLOW, value=62)
    await _set_mode(h, agent, "live")
    outcome = await rig.invoke(agent, "inv-live", data=_event_data())
    assert outcome.ok, outcome.record
    assert outcome.record.log == {
        "read": "65.0",
        "latest": "65.0",
        "marked": False,
        "change": "65.0",
    }


# ------------------------------------------------------- AC4: other agents


async def test_other_agents_never_see_the_overlay(h: Harness) -> None:
    writer = await _shadow_agent(h, "Writer")
    other_shadow = await _shadow_agent(h, "Other shadow")
    live = await h.agent(name="Live", kind="code", tools__ha=CONTROL)
    await _write(h, writer, "input_number", "set_value", FLOW, value=62)
    assert (await _read(h, writer, FLOW))["state"] == "62.0"
    for agent in (other_shadow, live):
        state = await _read(h, agent, FLOW)
        assert state["state"] == "65.0", agent.name
        assert "shadow" not in state
    found = await _calls(h, live, shadow=False).run(
        "ha.find_entities", {"domain": "input_number"}
    )
    assert found.ok, found.error
    assert [e["state"] for e in found.data if e["entity_id"] == FLOW] == ["65.0"]


async def test_a_test_invocation_gets_no_overlay(h: Harness) -> None:
    agent = await _shadow_agent(h)
    await _write(h, agent, "input_number", "set_value", FLOW, value=62)
    result = await _calls(h, agent, dry_run=True).run(
        "ha.get_state", {"entity_id": FLOW}
    )
    assert result.ok, result.error
    assert result.data["state"] == "65.0"


async def test_the_latest_map_of_another_agent_is_live(h: Harness) -> None:
    writer = await _shadow_agent(h, "Writer")
    other = await _shadow_agent(h, "Other")
    await _write(h, writer, "input_number", "set_value", FLOW, value=62)
    ctx = ToolContext(other, invocation_id="inv-x", origin="code")
    data = await h.executor.shadow_latest(ctx, _event_data())
    assert data["latest"][FLOW]["state"] == "65.0"
    mine = ToolContext(writer, invocation_id="inv-y", origin="code")
    data = await h.executor.shadow_latest(mine, _event_data())
    assert data["latest"][FLOW]["state"] == "62.0"


# ------------------------------------------------------ AC5: mode and age


async def test_a_change_to_live_ends_the_overlay(h: Harness) -> None:
    agent = await _shadow_agent(h)
    await _write(h, agent, "input_number", "set_value", FLOW, value=62)
    agent = await _set_mode(h, agent, "live")
    state = await _read(h, agent, FLOW)
    assert state["state"] == "65.0"
    assert "shadow" not in state
    # Back to shadow: the old would-be writes stay out of the overlay.
    agent = await _set_mode(h, agent, "shadow")
    state = await _read(h, agent, FLOW)
    assert state["state"] == "65.0"
    assert "shadow" not in state
    await _write(h, agent, "input_number", "set_value", FLOW, value=60)
    assert (await _read(h, agent, FLOW))["state"] == "60.0"


async def test_a_definition_change_in_shadow_mode_keeps_the_overlay(
    h: Harness,
) -> None:
    agent = await _shadow_agent(h)
    await _write(h, agent, "input_number", "set_value", FLOW, value=62)
    data = agent.definition.to_data()
    data["instructions"] = "Other words."
    agent = await h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    assert (await _read(h, agent, FLOW))["state"] == "62.0"


async def test_an_old_would_be_write_ends(h: Harness) -> None:
    agent = await _shadow_agent(h)
    await _write(h, agent, "input_number", "set_value", FLOW, value=62)
    now = datetime.now(UTC)
    found = await h.db.run(lambda conn: overlay_writes(conn, agent.id, {FLOW}, now))
    assert [w.data for w in found] == [{"value": 62}]
    later = now + timedelta(hours=25)
    found = await h.db.run(lambda conn: overlay_writes(conn, agent.id, {FLOW}, later))
    assert found == []
    short = ShadowLog(h.db, max_age=timedelta(seconds=0))
    assert await short.would_be_writes(agent.id, {FLOW}, later) == []


async def test_the_shadow_period_starts_at_the_change_to_shadow(h: Harness) -> None:
    live = await h.agent(name="Live", kind="code", tools__ha=CONTROL)
    assert await h.db.run(lambda conn: shadow_since(conn, live.id)) is None
    agent = await _set_mode(h, live, "shadow")
    since = await h.db.run(lambda conn: shadow_since(conn, agent.id))
    assert since is not None
    assert since == datetime.fromisoformat(agent.updated_at)


async def test_another_agent_id_reads_no_rows(h: Harness) -> None:
    writer = await _shadow_agent(h, "Writer")
    other = await _shadow_agent(h, "Other")
    await _write(h, writer, "input_number", "set_value", FLOW, value=62)
    now = datetime.now(UTC)
    found = await h.db.run(lambda conn: overlay_writes(conn, other.id, {FLOW}, now))
    assert found == []
    assert await ShadowLog(h.db).would_be_writes(writer.id, {LIGHT}, now) == []


async def test_a_live_agent_with_a_shadow_past_sees_no_request_data(
    hr: tuple[Harness, Rig],
) -> None:
    """The runtime leaves the data of a live agent as it is."""
    h, rig = hr
    agent = await _rig_agent(h, rig, "live")
    data = _event_data()
    fresh = await rig.agent(agent.id)
    outcome = await rig.runtime.invoke(
        fresh, "inv-plain", InvocationRequest(agent.id, "event", data=data)
    )
    assert outcome.ok, outcome.record
    assert outcome.record.log["latest"] == "65.0"


def test_the_overlay_keeps_a_later_live_report() -> None:
    """Task-141: last_reported is never before last_updated."""
    at = datetime(2026, 11, 30, 12, tzinfo=UTC)
    entry = OverlayEntry(FLOW, at, "input_number.set_value", state="62.0")
    earlier = (at - timedelta(minutes=5)).isoformat()
    later = (at + timedelta(minutes=5)).isoformat()
    for live, reported in ((earlier, at.isoformat()), (later, later)):
        data = {
            "state": "65.0",
            "attributes": {},
            "last_changed": earlier,
            "last_updated": earlier,
            "last_reported": live,
        }
        entry.apply(data)
        assert data["last_updated"] == at.isoformat()
        assert data["last_reported"] == reported
        assert data["last_reported"] >= data["last_updated"]
