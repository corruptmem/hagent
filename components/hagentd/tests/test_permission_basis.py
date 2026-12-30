"""TASK-277: a permission counts only for what it was made with.

Each test stops the app between a check and an act (``helpers.gate``), changes
the HA registries, the definition or the link to HA, and lets the app go on.
A call that the scope does not permit any more never reaches HA, and an answer
never holds data from outside the scope.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent, AgentDefinition
from hagent_app.machine import ha_api
from hagent_app.machine.ha_api import HAFailure, HAGateway, HAServices
from hagent_app.tools import ToolContext
from hagent_app.tools import registry as registry_module
from hagent_app.tools.audit import MACHINE_ORIGIN
from hagent_app.tools.registry import changed_entries
from hagent_app.tools.scope import agent_scope
from helpers.answers import taken
from helpers.fake_ha import FakeHA
from helpers.gate import LISTS, Gate, Pause
from helpers.home import DEV_KITCHEN, DEV_THERMO
from helpers.jump_clock import jump_clock
from helpers.tools import Harness, harness
from helpers.wait import WAIT_SECONDS, wait_until

START = "2026-12-29T00:00:00+00:00"
KITCHEN = {"tools__ha": {"level": "control", "scope": {"areas": ["kitchen"]}}}
LIGHT_ON = {
    "domain": "light",
    "service": "turn_on",
    "target": {"entity_id": "light.kitchen"},
}


def _logbook(ha: FakeHA, _msg: dict[str, Any]) -> list[dict[str, Any]]:
    """One row for each entity, also without a filter."""
    when = datetime.fromisoformat(START).timestamp() + 1800
    return [{"when": when, "entity_id": e, "message": "on"} for e in ha.states]


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        value.ha.handlers["logbook/get_events"] = _logbook
        yield value


def _gateway(h: Harness) -> HAGateway:
    return HAGateway(
        HAServices(
            reader=h.agents.reader,
            ha=h.client,
            states=h.states,
            grounds=h.grounds,
            executor=lambda: h.executor,
            registry=lambda: h.registry,
            audit=lambda: h.audit,
        )
    )


async def _at(gate: Gate | Pause) -> None:
    async with asyncio.timeout(WAIT_SECONDS):
        await gate.waiting.wait()


async def _settled(h: Harness) -> None:
    await wait_until(lambda: h.registry.settled() is not None)


async def _move_kitchen(h: Harness) -> None:
    """The device of the kitchen light goes to the lounge."""
    h.ha.entry("device", DEV_KITCHEN)["area_id"] = "lounge"
    await h.ha.registry_changed("device", DEV_KITCHEN)


async def _rows(h: Harness) -> list[dict[str, Any]]:
    return await h.db.run(
        lambda c: [dict(r) for r in c.execute("SELECT * FROM tool_audit ORDER BY id")]
    )


async def _doubt(h: Harness, _agent: Agent) -> None:
    # The other load has one entry in doubt already.
    await _move_kitchen(h)
    await wait_until(lambda: h.registry.status()["in_doubt"] == 2)


async def _loaded(h: Harness, _agent: Agent) -> None:
    loads = h.registry.reload_count
    await _move_kitchen(h)
    await wait_until(lambda: h.registry.reload_count > loads)
    await _settled(h)


async def _rescoped(h: Harness, agent: Agent) -> None:
    data = json.loads(agent.definition.model_dump_json())
    data["tools"]["ha"] = {"level": "control", "scope": {"areas": ["lounge"]}}
    await h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))


async def _deleted(h: Harness, agent: Agent) -> None:
    await h.agents.delete(agent.id)


async def _unlinked(h: Harness, _agent: Agent) -> None:
    await h.ha.restart()
    await wait_until(lambda: h.registry.stale)


CHANGES: list[Any] = [
    pytest.param(_doubt, "registry_changing", id="doubt"),
    pytest.param(_loaded, "out_of_scope", id="loaded"),
    pytest.param(_rescoped, "out_of_scope", id="definition"),
    pytest.param(_deleted, "tool_off", id="deleted"),
    pytest.param(_unlinked, "registry_unavailable", id="link"),
]


# ------------------------------------------- the audit write (M1)


@pytest.mark.parametrize(("change", "code"), CHANGES)
@pytest.mark.parametrize("path", ["executor", "channel"])
async def test_a_call_that_lost_its_scope_during_the_audit_write_stays_here(
    h: Harness,
    change: Callable[[Harness, Agent], Awaitable[None]],
    code: str,
    path: str,
) -> None:
    agent = await h.agent(**KITCHEN)
    gateway = _gateway(h)
    await gateway.scoped(agent.id)

    async def call() -> None:
        if path == "executor":
            result = await h.call(agent, "ha.call_service", LIGHT_ON)
            assert result.error_code == code
            return
        target = {"entity_id": "light.kitchen"}
        with pytest.raises(HAFailure):
            await gateway.call_service(
                agent.id, "light", "turn_on", None, target, return_response=False
            )

    gate = Gate(h.ha) if code == "registry_changing" else None
    if gate is not None:
        gate.__enter__()
        # A load for another entry runs already.
        await h.ha.registry_changed("entity", "light.hall")
    with Pause(h.audit, "begin") as pause:
        work = asyncio.create_task(call())
        await _at(pause)
        await change(h, agent)
        pause.open.set()
        await work
    if gate is not None:
        gate.__exit__()
    assert h.ha.commands_of("call_service") == []
    # The row says that the call did not run.
    [row] = await _rows(h)
    assert (row["decision"], row["status"], row["reason_code"]) == (
        "denied",
        "denied",
        code,
    )
    assert row["finished_at"] is not None


async def test_a_change_of_another_entry_does_not_stop_a_call(h: Harness) -> None:
    agent = await h.agent(**KITCHEN)
    with Gate(h.ha), Pause(h.audit, "begin") as pause:
        work = asyncio.create_task(h.call(agent, "ha.call_service", LIGHT_ON))
        await _at(pause)
        await h.ha.registry_changed("entity", "light.hall")
        await wait_until(lambda: h.registry.state == "changing")
        pause.open.set()
        assert (await work).ok
    assert len(h.ha.commands_of("call_service")) == 1
    [row] = await _rows(h)
    assert (row["decision"], row["status"]) == ("allowed", "ok")


def _reads(gateway: HAGateway, agent_id: str) -> dict[str, Callable[[], Any]]:
    names = ["light.kitchen", "switch.kettle"]
    query = {"statistic_ids": names, "start_time": START}
    return {
        "state": lambda: gateway.state(agent_id, "light.kitchen"),
        "states": lambda: gateway.states(agent_id),
        "history": lambda: gateway.history(agent_id, START, None, names, {}),
        "history of all": lambda: gateway.history(agent_id, START, None, None, {}),
        "logbook": lambda: gateway.logbook(agent_id, START, None, names),
        "logbook of all": lambda: gateway.logbook(agent_id, START, None, None),
        "statistics": lambda: gateway.statistics(agent_id, query),
        "registry": lambda: gateway.registry_list(agent_id, "entity"),
    }


READS = list(_reads(None, ""))  # type: ignore[arg-type]


@pytest.mark.parametrize("change", [_loaded, _rescoped])
@pytest.mark.parametrize("name", READS)
async def test_a_read_uses_the_scope_after_the_audit_write(
    h: Harness, name: str, change: Callable[[Harness, Agent], Awaitable[None]]
) -> None:
    agent = await h.agent(**KITCHEN)
    read = _reads(_gateway(h), agent.id)[name]
    # Else the test proves nothing.
    assert "'light.kitchen'" in repr(await taken(read()))
    h.reset()
    with Pause(h.audit, "begin") as pause:
        work = asyncio.create_task(taken(read()))
        await _at(pause)
        await change(h, agent)
        pause.open.set()
        try:
            answer = await work
        except HAFailure as err:
            answer = err.code
    assert "light.kitchen" not in repr(answer).replace("light.kitchen_spot", "")
    # HA got no command that names the light.
    assert "light.kitchen'" not in repr(h.ha.ha_commands())


PAGED = {
    "history": "history/history_during_period",
    "statistics": "recorder/statistics_during_period",
}


@pytest.mark.parametrize("name", PAGED)
@pytest.mark.parametrize("path", ["tool", "channel"])
@pytest.mark.parametrize("first", ["time zone", "page"])
async def test_each_page_is_a_new_read(
    h: Harness, name: str, path: str, first: str
) -> None:
    """The scope ends after the first command of the read. HA gets no other
    one."""
    agent = await h.agent(**KITCHEN)
    gateway = _gateway(h)
    ids = ["light.kitchen"]
    # A time with no zone needs the configuration of HA first. A long time
    # needs pages.
    start, end = "2026-01-01T00:00:00", "2026-12-29T00:00:00"
    if first == "page":
        start, end = f"{start}+00:00", f"{end}+00:00"
    times = {"start_time": start, "end_time": end}
    query = {"statistic_ids": ids, "period": "5minute", **times}

    async def read() -> str | None:
        key = "entity_ids" if name == "history" else "statistic_ids"
        if path == "tool":
            arguments = {key: ids, "start": start, "end": end}
            result = await h.call(agent, f"ha.get_{name}", arguments)
            assert result.data is None
            return result.error_code
        try:
            if name == "history":
                await gateway.history(agent.id, start, end, ids, {})
            else:
                await gateway.statistics(agent.id, query)
        except HAFailure as err:
            return err.code
        return None

    h.reset()
    with Pause(h.client, "command_sized") as pause:
        work = asyncio.create_task(read())
        await _at(pause)
        await _rescoped(h, agent)
        pause.open.set()
        expected = "out_of_scope" if path == "tool" else "ha_unavailable"
        assert await work == expected
    sent = [c["type"] for c in h.ha.ha_commands()]
    assert sent == (["get_config"] if first == "time zone" else [PAGED[name]])
    if path == "channel":
        assert (await _rows(h))[-1]["status"] == "error"


async def test_the_state_that_was_permitted_reaches_the_agent(h: Harness) -> None:
    """The time of the check of a small read is the time when the app takes
    the data. A later change does not take the answer back."""
    agent = await h.agent(**KITCHEN)
    read = _reads(_gateway(h), agent.id)["state"]
    with Pause(h.audit, "finish", before=True) as pause:
        work = asyncio.create_task(read())
        await _at(pause)
        await _rescoped(h, agent)
        pause.open.set()
        assert "'light.kitchen'" in repr(await work)


@pytest.mark.parametrize("name", [n for n in READS if n != "state"])
async def test_a_large_answer_uses_the_scope_of_its_last_moment(
    h: Harness, name: str
) -> None:
    """TASK-188: the app waits a second time, for the text of the answer."""
    agent = await h.agent(**KITCHEN)
    read = _reads(_gateway(h), agent.id)[name]
    with Pause(h.audit, "finish", before=True) as pause:
        work = asyncio.create_task(taken(read()))
        await _at(pause)
        await _rescoped(h, agent)
        pause.open.set()
        try:
            found = repr(await work)
        except HAFailure as err:
            found = err.code
    assert "'light.kitchen'" not in found


@pytest.mark.parametrize("change", [_loaded, _rescoped])
async def test_a_search_gives_one_registry_view(
    h: Harness, change: Callable[[Harness, Agent], Awaitable[None]]
) -> None:
    agent = await h.agent(**KITCHEN)
    ctx = ToolContext(agent, origin=MACHINE_ORIGIN)

    async def search() -> list[str]:
        result = await h.executor.execute(ctx, "ha.find_entities", {})
        assert result.ok
        return [e["entity_id"] for e in result.data]

    assert "light.kitchen" in await search()
    with Pause(h.audit, "begin") as pause:
        work = asyncio.create_task(search())
        await _at(pause)
        await change(h, agent)
        pause.open.set()
        found = await work
    current = await h.agents.get(agent.id)
    scope = agent_scope(current.definition, h.registry.current())
    assert found
    assert "light.kitchen" not in found
    assert all(scope.read.contains(e) for e in found)


# ------------------------------------------- the registry lists


def _ids(entries: list[dict[str, Any]], which: str) -> list[str]:
    key = {"device": "id"}.get(which, f"{which}_id")
    return sorted(e[key] for e in entries)


@pytest.mark.parametrize("which", ["entity", "device", "area"])
async def test_a_registry_list_comes_from_one_view(h: Harness, which: str) -> None:
    """The thermostat moves to the kitchen device between two lists. Its old
    device and its old area are outside the scope before and after."""
    agent = await h.agent(**KITCHEN)
    gateway = _gateway(h)
    before = _ids(await taken(gateway.registry_list(agent.id, which)), which)
    command = "config/entity_registry/list"
    with Pause(h.client, "command_sized", lambda m: m["type"] == command) as pause:
        work = asyncio.create_task(taken(gateway.registry_list(agent.id, which)))
        await _at(pause)
        h.ha.entry("entity", "climate.lounge")["device_id"] = DEV_KITCHEN
        loads = h.registry.reload_count
        await h.ha.registry_changed("entity", "climate.lounge")
        await wait_until(lambda: h.registry.reload_count > loads)
        await _settled(h)
        pause.open.set()
        found = _ids(await work, which)
    assert found == _ids(await taken(gateway.registry_list(agent.id, which)), which)
    if which == "entity":
        assert set(found) - set(before) == {"climate.lounge"}
    else:
        assert found == before


async def test_a_registry_list_of_a_deleted_agent_stops(h: Harness) -> None:
    agent = await h.agent(**KITCHEN)
    gateway = _gateway(h)
    h.reset()
    with Pause(h.client, "command_sized") as pause:
        work = asyncio.create_task(gateway.registry_list(agent.id, "area"))
        await _at(pause)
        await _deleted(h, agent)
        pause.open.set()
        with pytest.raises(HAFailure) as info:
            await work
    assert info.value.code == "not_found"
    assert [c["type"] for c in h.ha.commands] == [LISTS[0]]


async def test_a_registry_list_gives_up_when_each_try_meets_a_change(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await h.agent(**KITCHEN)
    gateway = _gateway(h)
    sized = h.client.command_sized

    async def changing(message: Any) -> Any:
        answer = await sized(message)
        h.registry._new_view()  # as each registry event does
        return answer

    monkeypatch.setattr(h.client, "command_sized", changing)
    h.reset()
    with pytest.raises(HAFailure) as info:
        await gateway.registry_list(agent.id, "area")
    assert info.value.code == "ha_unavailable"
    assert "try again in a few seconds" in info.value.message
    assert len(h.ha.commands) == ha_api.MAX_READS


# ------------------------------------------- the set-up of a link (M2)


async def test_a_lost_link_ends_a_basis_with_no_registry(h: Harness) -> None:
    agent = await h.agent(**KITCHEN)
    basis = h.grounds.take(agent, registry=False)
    await h.ha.registry_changed("entity", "light.hall")
    await wait_until(lambda: h.registry.state == "changing")
    assert h.grounds.holds(basis)
    await h.ha.drop()
    await wait_until(lambda: not h.grounds.holds(basis))


async def test_a_load_that_waits_does_not_start_in_the_set_up(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The link is lost in the pause before a load."""
    await h.ha.registry_changed("entity", "light.hall")
    loads = h.registry.reload_count
    await wait_until(lambda: h.registry.reload_count > loads)
    monkeypatch.setattr(registry_module, "LOAD_PAUSE_SECONDS", 0.3)
    # The link is lost and back in the pause, also on a busy machine.
    with jump_clock(monkeypatch):
        await h.ha.registry_changed("entity", "light.hall")
        await wait_until(lambda: h.registry.state == "changing")
        task = h.registry._task
        assert task is not None
        with Pause(h.client, "_send_subscribe", before=True) as pause:
            await h.ha.restart()
            h.ha.up()
            await _at(pause)
            assert not task.done()
            h.ha.commands.clear()
            await wait_until(task.done)
            assert h.ha.commands_of(LISTS[0]) == []
    await _settled(h)


async def test_no_load_counts_before_all_subscriptions_are_back(h: Harness) -> None:
    agent = await h.agent(**KITCHEN)
    gateway = _gateway(h)
    loads = h.registry.reload_count
    device = "device_registry_updated"
    with Pause(
        h.client, "_send_subscribe", lambda sub: sub.event_type == device, before=True
    ) as pause:
        await h.ha.restart()
        h.ha.up()
        await _at(pause)
        # HA tells the app the changes of entities, not of devices.
        h.ha.commands.clear()
        await h.ha.registry_changed("entity", "light.hall")
        await _move_kitchen(h)
        await h.ha.set_state("light.kitchen", "on")
        await h.client.command({"type": "get_config"})  # the event is here
        assert not h.client.connected
        assert h.registry.stale
        assert h.ha.commands_of(LISTS[0]) == []
        with pytest.raises(HAFailure) as info:
            await gateway.state(agent.id, "light.kitchen")
        assert info.value.code == "ha_unavailable"
        result = await h.call(agent, "ha.call_service", LIGHT_ON)
        assert result.error_code == "registry_unavailable"
        assert h.registry.reload_count == loads
    await _settled(h)
    result = await h.call(agent, "ha.call_service", LIGHT_ON)
    assert result.error_code == "out_of_scope"
    assert h.ha.commands_of("call_service") == []


# ------------------------------------------- malformed events (M4)

OLD, NEW = "light.kitchen", "light.renamed"


@pytest.mark.parametrize(
    "data",
    [
        {"entity_id": NEW, "changes": {"entity_id": OLD}},
        {"entity_id": NEW, "old_entity_id": OLD, "changes": {}},
        {"entity_id": NEW, "old_entity_id": OLD},
        {
            "entity_id": NEW,
            "old_entity_id": "light.hall",
            "changes": {"entity_id": OLD},
        },
        {"entity_id": NEW, "old_entity_id": NEW, "changes": {"entity_id": NEW}},
        {"entity_id": NEW, "old_entity_id": 7, "changes": {"entity_id": 7}},
        {"entity_id": NEW, "changes": ["entity_id"]},
        {"entity_id": NEW},
        # The form of a plain update, but no load and no event showed the ID.
        {"entity_id": NEW, "changes": {}},
        {"entity_id": "Light Kitchen", "changes": {}},
        {"entity_id": ["light.renamed"], "changes": {}},
        {"changes": {}},
        {"entity_id": OLD, "changes": {}, "action": []},
        {"entity_id": OLD, "changes": {}, "action": {}},
        {"entity_id": OLD, "changes": {}, "action": None},
    ],
)
async def test_a_rename_that_does_not_name_both_ids_doubts_all(
    h: Harness, data: dict[str, Any]
) -> None:
    agent = await h.agent(**KITCHEN)
    with Gate(h.ha):
        h.ha.entry("entity", OLD)["entity_id"] = NEW
        await h.ha.fire_event("entity_registry_updated", {"action": "update", **data})
        await wait_until(lambda: h.registry.stale)
        result = await h.call(agent, "ha.call_service", LIGHT_ON)
        assert result.error_code == "registry_unavailable"
    await _settled(h)
    result = await h.call(agent, "ha.call_service", LIGHT_ON)
    assert not result.ok
    assert h.ha.commands_of("call_service") == []


@pytest.mark.parametrize("data", [None, "x", 7, [], ["entity_id"]])
@pytest.mark.parametrize("kind", ["entity", "device", "area", "floor", "label"])
def test_an_event_with_no_object_doubts_all(kind: str, data: Any) -> None:
    event = {"event_type": f"{kind}_registry_updated", "data": data}
    assert changed_entries(event) is None


def test_a_rename_of_ha_core_names_both_ids() -> None:
    changes = {"entity_id": OLD}
    data = {"action": "update", "entity_id": NEW, "changes": changes}
    event = {
        "event_type": "entity_registry_updated",
        "data": {**data, "old_entity_id": OLD},
    }
    assert changed_entries(event) == ("entities", (NEW, OLD))


# ------------------------------------------- the pause between loads (S5)


async def test_a_burst_with_no_entry_keeps_the_pause(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registry_module, "LOAD_PAUSE_SECONDS", 0.5)
    # Only a wait takes time on this clock, not the work of a busy machine.
    with jump_clock(monkeypatch):
        await h.ha.registry_changed("entity", "light.hall")
        loads = h.registry.reload_count
        await wait_until(lambda: h.registry.reload_count > loads)
        h.ha.commands.clear()
        for _ in range(12):
            await h.ha.registry_updated("area")
            # It refuses at once, and until the end of the pause.
            await wait_until(lambda: h.registry.stale, limit=1)
            await asyncio.sleep(0.035)
        await _settled(h)
    # The events took 0.5 s, so at most two pauses began.
    assert len(h.ha.commands_of(LISTS[0])) <= 3


async def test_a_reconnect_does_not_wait_for_the_pause(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registry_module, "LOAD_PAUSE_SECONDS", 3600.0)
    loads = h.registry.reload_count
    # The first change waits for the pause of the first load, or it starts it.
    await h.ha.registry_changed("entity", "light.hall")
    await wait_until(lambda: h.registry.state == "changing")
    await h.ha.restart()
    h.ha.up()
    await wait_until(lambda: h.registry.reload_count > loads)
    await _settled(h)


# ------------------------------------------- a wider refusal (S2)


async def test_a_label_change_refuses_the_entities_of_its_device(h: Harness) -> None:
    """The label does not matter for a scope with only an area. The app keeps
    one set of touched entities for each way into a scope, so it refuses the
    thermostat until the load ends. Other calls go on."""
    lounge = await h.agent(
        tools__ha={"level": "control", "scope": {"areas": ["lounge"]}}
    )
    kitchen = await h.agent(**KITCHEN)
    call = {
        "domain": "climate",
        "service": "set_temperature",
        "target": {"entity_id": "climate.lounge"},
        "data": {"temperature": 20},
    }
    assert "heating" in h.ha.entry("device", DEV_THERMO)["labels"]
    with Gate(h.ha):
        for n in range(5):
            h.ha.entry("label", "heating")["name"] = f"Heating {n}"
            await h.ha.registry_changed("label", "heating")
            await wait_until(lambda: h.registry.state == "changing")
            refused = await h.call(lounge, "ha.call_service", call)
            assert refused.error_code == "registry_changing"
            assert (await h.call(kitchen, "ha.call_service", LIGHT_ON)).ok
    await _settled(h)
    assert (await h.call(lounge, "ha.call_service", call)).ok
