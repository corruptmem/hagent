"""Tests of the state writes per agent message (TASK-179).

A message for one agent must write only the entities of that agent, and
only the entities whose state data changed. A link change writes each
entity. The tests count the state writes with the HA events
``state_changed`` and ``state_reported``: HA fires the second one for a
write that changes no state and no attribute.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

import pytest
from custom_components.hagent import const
from custom_components.hagent.const import DOMAIN
from homeassistant.const import (
    EVENT_STATE_CHANGED,
    EVENT_STATE_REPORTED,
    STATE_UNAVAILABLE,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from .conftest import FakeApp, agent, messages, setup_entry, wait_for

A = "agent-1"
B = "agent-2"
# The context of the output values in the shared fixture.
FIXTURE_CONTEXT = "01JABCDEFGHJKMNPQRSTVWXYZ0"


@pytest.fixture(autouse=True)
def fast_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(const, "BACKOFF_INITIAL", 0.05)
    monkeypatch.setattr(const, "BACKOFF_MAX", 0.1)


def output(**changes: Any) -> dict[str, Any]:
    """The room output of the shared fixture, with changes."""
    value: dict[str, Any] = messages()["hello"]["agents"][0]["outputs"][0]
    value.update(changes)
    return value


def outputs(count: int, **changes: Any) -> list[dict[str, Any]]:
    """``count`` sensor outputs with the keys ``out0`` to ``out<count-1>``."""
    return [
        output(key=f"out{n}", name=f"Out {n}", value=f"v{n}", **changes)
        for n in range(count)
    ]


def agent_a(**changes: Any) -> dict[str, Any]:
    changes.setdefault("outputs", outputs(3))
    return agent(**changes)


def agent_b(**changes: Any) -> dict[str, Any]:
    changes.setdefault("outputs", outputs(3))
    return agent(id=B, name="Lights", **changes)


def entity_ids(hass: HomeAssistant, entry: MockConfigEntry, agent_id: str) -> set[str]:
    """The entity IDs of the entities of one agent."""
    return {
        e.entity_id
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if e.unique_id.startswith(f"{agent_id}_")
    }


def output_id(hass: HomeAssistant, agent_id: str, key: str) -> str:
    found = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{agent_id}_output_{key}"
    )
    assert found is not None
    return found


class Writes:
    """Counts the state writes of each entity."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.counts: Counter[str] = Counter()
        self.contexts: list[tuple[str, str]] = []

        @callback
        def count(event: Event[Any]) -> None:
            self.counts[event.data["entity_id"]] += 1
            self.contexts.append((event.data["entity_id"], event.context.id))

        @callback
        def every(_data: Any) -> bool:
            return True

        hass.bus.async_listen(EVENT_STATE_CHANGED, count)
        hass.bus.async_listen(EVENT_STATE_REPORTED, count, event_filter=every)

    def of(self, ids: set[str]) -> int:
        return sum(self.counts[i] for i in ids)


async def start(
    hass: HomeAssistant, fake_app: FakeApp
) -> tuple[MockConfigEntry, set[str], set[str]]:
    fake_app.revision = 10
    fake_app.agents = [agent_a(), agent_b()]
    entry = await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: len(entity_ids(hass, entry, B)) > 3)
    await hass.async_block_till_done()
    ids_a = entity_ids(hass, entry, A)
    ids_b = entity_ids(hass, entry, B)
    assert ids_a
    assert ids_b
    assert not ids_a & ids_b
    return entry, ids_a, ids_b


async def push(
    hass: HomeAssistant,
    fake_app: FakeApp,
    entry: MockConfigEntry,
    snapshot: dict[str, Any],
) -> None:
    """Send one agent message and wait until the runtime took it."""
    runtime = entry.runtime_data
    old = runtime.agents.get(snapshot["id"])
    await fake_app.push({"type": "agent", "agent": snapshot})
    await wait_for(hass, lambda: runtime.agents.get(snapshot["id"]) is not old)
    await hass.async_block_till_done()


async def test_a_changed_output_writes_only_its_entity(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    entry, _ids_a, ids_b = await start(hass, fake_app)
    writes = Writes(hass)

    changed = outputs(3)
    changed[1].update(
        value="new", value_at="2026-01-01T09:00:00+00:00", context_id="01JCTX"
    )
    await push(hass, fake_app, entry, agent_a(outputs=changed))

    out1 = output_id(hass, A, "out1")
    state = hass.states.get(out1)
    assert state is not None
    assert state.state == "new"
    assert state.context.id == "01JCTX"
    # No entity of agent B writes. Of agent A, only the changed output
    # writes: the agent fields and the other outputs are the same.
    assert writes.of(ids_b) == 0
    assert writes.counts == Counter({out1: 1})


async def test_the_same_value_at_a_new_time_writes_with_the_new_context(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    entry, _ids_a, _ids_b = await start(hass, fake_app)
    writes = Writes(hass)

    changed = outputs(3)
    changed[1].update(value_at="2026-01-01T09:00:00+00:00", context_id="01JCTX")
    await push(hass, fake_app, entry, agent_a(outputs=changed))

    out1 = output_id(hass, A, "out1")
    state = hass.states.get(out1)
    assert state is not None
    assert state.state == "v1"
    # The state and the attributes are the same, so HA keeps the state
    # object and fires ``state_reported`` with the context of the write.
    assert writes.counts == Counter({out1: 1})
    assert writes.contexts == [(out1, "01JCTX")]


async def test_an_unchanged_snapshot_writes_nothing(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    entry, ids_a, ids_b = await start(hass, fake_app)
    writes = Writes(hass)

    await push(hass, fake_app, entry, agent_a())
    await push(hass, fake_app, entry, agent_b())

    assert writes.of(ids_a | ids_b) == 0


async def test_an_agent_field_change_writes_only_the_entity_that_shows_it(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    entry, _ids_a, _ids_b = await start(hass, fake_app)
    writes = Writes(hass)

    await push(hass, fake_app, entry, agent_a(status="running", running=1))

    status = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{A}_status")
    assert status is not None
    current = hass.states.get(status)
    assert current is not None
    assert current.state == "running"
    # Only the status sensor shows the changed fields.
    assert writes.counts == Counter({status: 1})


async def test_withheld_outputs_write_each_output_of_that_agent(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    entry, _ids_a, ids_b = await start(hass, fake_app)
    writes = Writes(hass)

    withheld = agent_a(outputs_withheld=True)
    del withheld["outputs"]
    del withheld["devices"]
    await push(hass, fake_app, entry, withheld)

    for n in range(3):
        state = hass.states.get(output_id(hass, A, f"out{n}"))
        assert state is not None
        assert state.state == STATE_UNAVAILABLE
        # The agent did not make this change, so the write must not carry
        # the context of the last value (review S1).
        assert state.context.id != FIXTURE_CONTEXT
    assert writes.of(ids_b) == 0


async def test_a_link_change_writes_every_entity(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    _entry, ids_a, ids_b = await start(hass, fake_app)
    writes = Writes(hass)

    await fake_app.drop()
    await wait_for(
        hass,
        lambda: all(
            (s := hass.states.get(i)) is not None and s.state == STATE_UNAVAILABLE
            for i in ids_a | ids_b
        ),
    )
    assert all(writes.counts[i] >= 1 for i in ids_a | ids_b)

    await wait_for(
        hass,
        lambda: all(
            (s := hass.states.get(i)) is not None and s.state != STATE_UNAVAILABLE
            for i in ids_a | ids_b
        ),
    )


async def test_the_hello_after_a_reconnect_writes_a_changed_output(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    _entry, _ids_a, _ids_b = await start(hass, fake_app)
    out1 = output_id(hass, A, "out1")

    changed = outputs(3)
    changed[1].update(
        value="new", value_at="2026-01-01T09:00:00+00:00", context_id="01JCTX"
    )
    fake_app.agents = [agent_a(outputs=changed), agent_b()]
    await fake_app.drop()

    await wait_for(
        hass, lambda: (s := hass.states.get(out1)) is not None and s.state == "new"
    )
