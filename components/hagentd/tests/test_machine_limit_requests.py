"""TASK-301: an agent asks for a larger machine, and a person decides.

The test plays the agent over its UNIX socket, the person over the management API and
Incus with the fake. The rule: no call of an agent changes a limit in Incus."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.machine.grants import RequestError
from hagent_app.machine.lifecycle import machine_name
from hagent_app.machine.pool import DiskUse
from helpers.wait import wait_until
from test_machine_requests import Env
from test_machine_requests import env as env  # noqa: PLC0414 - the fixture

REASON = "The import needs 1.5 GB at its peak."
MIB = 2**20


def _instance(env: Env, agent: Agent) -> dict[str, Any]:
    name = machine_name(env.machine._machines().config, agent.id)
    found: dict[str, Any] = env.fake.instances[name]
    return found


def _incus(env: Env, agent: Agent) -> tuple[str, str, str, int]:
    data = _instance(env, agent)
    config = data["config"]
    size = int(data["devices"]["root"]["size"].removesuffix("B"))
    return (
        config["limits.memory"],
        config["limits.cpu.allowance"],
        config["limits.processes"],
        size // 2**30,
    )


def _settings(env: Env, **values: int) -> None:
    """A person raised the machine settings."""
    config = env.machine._config
    assert config is not None
    for name, value in values.items():
        object.__setattr__(config, name, value)


async def _own(env: Env) -> Agent:
    """An agent with 1228 MiB that a person set only in Incus. The settings permit
    4096 MiB."""
    _settings(env, memory_mib=4096, cpu_percent=200, disk_gib=20, processes=4000)
    limits = {"memory_mib": 1024, "cpus": 1, "disk_gib": 10, "processes": 2000}
    agent = await env.agent(machine={"limits": limits})
    _instance(env, agent)["config"]["limits.memory"] = "1228MiB"
    return agent


async def _ask(env: Env, agent: Agent, status: int = 201, **limits: Any) -> Any:
    body = {"kind": "limits", "reason": REASON, "limits": limits}
    code, found = await env.call(agent, "POST", "/requests", body)
    assert code == status, found
    return found


async def _definition(env: Env, agent: Agent) -> dict[str, Any]:
    definition: AgentDefinition = (await env.current(agent)).definition
    return definition.machine.limits.model_dump()


async def _use(env: Env, agent: Agent, memory: int, kills: int = 0) -> None:
    """The next look of the app sees this use."""
    name = machine_name(env.machine._machines().config, agent.id)
    _instance(env, agent)["last_used_at"] = "2026-12-01T00:00:00Z"
    values = {
        "memory_MemTotal_bytes": 4096 * MIB,
        "memory_MemFree_bytes": (4096 - memory) * MIB,
        "memory_OOM_kills_total": kills,
        "procs_total": 30,
    }
    labels = f'name="{name}",project="default"'
    env.fake.metrics = "".join(
        f"incus_{k}{{{labels}}} {v}\n" for k, v in values.items()
    )
    assert env.machine.records is not None
    assert await env.machine.records.look(metrics=True)


async def _approve(env: Env, agent: Agent, request: Any, **body: Any) -> Any:
    """The approval of the card that the person sees now."""
    part = {"subset": body["subset"]} if "subset" in body else {}
    _, seen = await env.decide(agent, request, "approve", dry_run=True, **part)
    limits = (seen.get("grant") or {}).get("base_limits", {})
    body = {"base_limits": limits, **body}
    return await env.decide(agent, request, "approve", **body)


async def test_a_person_sees_the_numbers_and_approves(env: Env) -> None:
    env.fake.host["memory"]["total"] = 4096 * MIB
    agent = await _own(env)
    await env.agent(machine={"limits": {"memory_mib": 3000}})
    await _use(env, agent, 900)
    await _use(env, agent, 1100, kills=2)
    # The page of the agent shows the kills too.
    problems = await env.machine.problems(agent, waiting=False)
    assert (
        "stopped 2 processes" in {p.code: p.message for p in problems}["memory_kills"]
    )
    before = _incus(env, agent)
    request = await _ask(env, agent, memory_mib=2048)
    assert request["limits"] == {"memory_mib": 2048}
    assert request["needs_setting"] == {}
    # Nothing changed for the machine.
    assert _incus(env, agent) == before
    _, page = await env.manage(agent, "GET", "/requests?state=open")
    [card] = page["requests"]
    assert card["title"] == "Machine limits request: memory 2048 MiB"
    assert card["grant"]["changes"] == ["Memory: 1228 to 2048 MiB (1.7 times)"]
    [row] = card["machine"]["limits"]
    assert (row["now"], row["wanted"], row["used"], row["peak"]) == (
        1228,
        2048,
        1100,
        1100,
    )
    # A warning only: all machines together can use more than the host has.
    assert (row["host_total"], row["all_limits"]) == (4096, 5048)
    assert row["over_host"] is True
    assert card["machine"]["memory_kills_day"] == 2
    starts = env.fake.writes()
    status, found = await _approve(env, agent, request, note="Fine")
    assert status == 200, found
    assert found["state"] == "approved"
    # Incus has it at once, and the machine did not restart.
    assert _incus(env, agent) == ("2048MiB", *before[1:])
    new = env.fake.writes()[len(starts) :]
    assert not [w for w in new if (w[2] or {}).get("action")]
    assert (await _definition(env, agent))["memory_mib"] == 2048
    [item] = await env.items(agent)
    data = item["data"]
    assert (data["decision"], data["note"]) == ("approved", "Fine")
    assert data["changes"] == ["Memory: 1228 to 2048 MiB (1.7 times)"]


async def test_a_person_approves_a_smaller_amount(env: Env) -> None:
    agent = await _own(env)
    request = await _ask(env, agent, memory_mib=4096, disk_gib=20)
    subset = {"memory_mib": 1536}
    status, preview = await env.decide(
        agent, request, "approve", subset=subset, dry_run=True
    )
    assert status == 200
    assert preview["grant"]["changes"] == ["Memory: 1228 to 1536 MiB (1.3 times)"]
    assert _incus(env, agent)[0] == "1228MiB"
    status, found = await _approve(env, agent, request, subset=subset)
    assert status == 200, found
    assert found["state"] == "partially_approved"
    assert found["decision"]["not_granted"] == {"memory_mib": 4096, "disk_gib": 20}
    assert _incus(env, agent) == ("1536MiB", "100ms/100ms", "2000", 10)


async def test_deny_and_expiry_tell_the_agent_not_to_repeat(env: Env) -> None:
    agent = await _own(env)
    before = _incus(env, agent)
    first = await _ask(env, agent, memory_mib=2048)
    await env.decide(agent, first, "deny", note="Use a smaller model first")
    second = await _ask(env, agent, memory_mib=2048)
    assert second["id"] != first["id"]
    env.clock.shift = timedelta(days=30)
    assert env.machine.requests is not None
    assert await env.machine.requests.expire() == 1
    env.clock.shift = timedelta()
    denied, expired = [i["data"] for i in await env.items(agent)]
    assert (denied["decision"], denied["note"]) == (
        "denied",
        "Use a smaller model first",
    )
    assert expired["decision"] == "expired"
    assert "Do not ask again at once" in expired["note"]
    assert _incus(env, agent) == before


async def test_a_request_above_the_setting_tells_both(env: Env) -> None:
    agent = await _own(env)
    request = await _ask(env, agent, memory_mib=8192)
    assert request["needs_setting"] == {"memory_mib": 4096}
    _, page = await env.manage(agent, "GET", "/requests?state=open")
    [card] = page["requests"]
    assert card["grant"] is None
    assert "Raise the setting first" in card["grant_problem"]["message"]
    assert card["machine"]["limits"][0]["needs_setting"] is True
    status, found = await _approve(env, agent, request)
    assert (status, found["error"]["code"]) == (409, "conflict")
    assert _incus(env, agent)[0] == "1228MiB"
    # Up to the setting works, and so does all of it after a new setting.
    _settings(env, memory_mib=8192)
    status, found = await _approve(env, agent, request)
    assert (status, found["state"]) == (200, "approved")
    assert _incus(env, agent)[0] == "8192MiB"


async def test_an_agent_cannot_change_a_limit(env: Env) -> None:
    """Its calls reach only the request. The routes of a decision are not in the
    channel, and the definition stays."""
    agent = await _own(env)
    request = await _ask(env, agent, memory_mib=2048)
    before, version = _incus(env, agent), (await env.current(agent)).version
    path = f"/requests/{request['id']}"
    body = {"base_version": version}
    for method, where in (
        ("POST", f"{path}/approve"),
        ("POST", f"{path}/undo"),
        ("PUT", path),
        ("PATCH", path),
        ("PUT", "/self/limits"),
        ("PATCH", "/self/limits"),
        ("POST", "/self/limits"),
        ("PUT", "/self"),
    ):
        status, _ = await env.call(agent, method, where, body)
        assert status in {404, 405}, (method, where)
    for limits in ({"memory_mib": 1000}, {"memory_mib": 1228}):
        found = await _ask(env, agent, 409, **limits)
        assert found["error"]["code"] == "conflict"
    for wrong in ({}, {"memory_mib": "9"}, {"swap": 5}, {"memory_mib": 0}):
        await _ask(env, agent, 400, **wrong)
    assert _incus(env, agent) == before
    assert (await env.current(agent)).version == version


async def test_a_fault_of_incus_saves_nothing(env: Env) -> None:
    agent = await _own(env)
    request = await _ask(env, agent, memory_mib=2048)
    version = (await env.current(agent)).version
    env.fake.refused_config = {"limits.memory"}
    status, found = await _approve(env, agent, request)
    assert (status, found["error"]["code"]) == (503, "machine_unavailable")
    assert (await env.current(agent)).version == version
    assert await env.items(agent) == []
    env.fake.refused_config = set()
    _, found = await _approve(env, agent, request)
    await _use(env, agent, 600)
    env.fake.refused_config = {"limits.memory"}
    at = found["decision"]["at"]
    status, _ = await env.decide(agent, request, "undo", decided_at=at)
    assert status == 503
    assert (await _definition(env, agent))["memory_mib"] == 2048
    _, page = await env.manage(agent, "GET", "/requests?state=all")
    assert page["requests"][0]["state"] == "approved"


async def test_an_approval_needs_the_values_of_the_card(env: Env) -> None:
    agent = await _own(env)
    request = await _ask(env, agent, memory_mib=2048)
    config = _instance(env, agent)["config"]
    seen = {"memory_mib": 1228}
    assert (await env.decide(agent, request, "approve"))[0] == 400
    # A person changed the live limit, or the setting, after the card came.
    config["limits.memory"] = "1500MiB"
    status, _ = await _approve(env, agent, request, base_limits=seen)
    assert (status, config["limits.memory"]) == (409, "1500MiB")
    config["limits.memory"] = "1228MiB"
    _settings(env, memory_mib=1800)
    status, _ = await _approve(env, agent, request, base_limits=seen)
    assert (status, config["limits.memory"]) == (409, "1228MiB")
    _, page = await env.manage(agent, "GET", "/requests?state=open")
    assert len(page["requests"]) == 1


async def test_a_stop_before_the_save_keeps_the_live_limits(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Incus has the limits of a decision, and the app stops before it saves it."""
    agent = await _own(env)
    request = await _ask(env, agent, memory_mib=2048)
    write = env.machine.write_limits

    async def cut(*args: Any) -> None:
        await write(*args)
        raise RequestError("conflict", "the app stopped")

    async def cut_decision(what: str, **body: Any) -> None:
        with monkeypatch.context() as patch:
            patch.setattr(env.machine, "write_limits", cut)
            if what == "undo":
                status, _ = await env.decide(agent, request, "undo", **body)
            else:
                status, _ = await _approve(env, agent, request)
        assert status == 409
        await env.machine.converge(agent.id)

    await cut_decision("approve")
    assert _incus(env, agent)[0] == "2048MiB"
    assert (await _definition(env, agent))["memory_mib"] == 1024
    _, page = await env.manage(agent, "GET", "/requests?state=open")
    assert len(page["requests"]) == 1
    _instance(env, agent)["config"]["limits.memory"] = "1228MiB"
    _, found = await _approve(env, agent, request)
    await _use(env, agent, 600)
    at = found["decision"]["at"]
    await cut_decision("undo", decided_at=at)
    assert _incus(env, agent)[0] == "1228MiB"
    # The person can end the undo.
    status, _ = await env.decide(agent, request, "undo", decided_at=at)
    await env.machine.converge(agent.id)
    assert (status, _incus(env, agent)[0]) == (200, "1228MiB")
    assert (await _definition(env, agent))["memory_mib"] == 1024


async def test_an_undo_reads_the_use_of_the_disk_now(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await _own(env)
    request = await _ask(env, agent, disk_gib=20)
    _, found = await _approve(env, agent, request)
    machines = env.machine._machines()
    used = 8

    async def disk(agent_id: str) -> DiskUse:
        image = machines.image_bytes(agent_id)
        return DiskUse(image + used * 2**30, image + 20 * 2**30)

    monkeypatch.setattr(machines, "disk_use", disk)
    await _use(env, agent, 600)
    # The agent writes more after the last look of the app.
    used = 12
    at = found["decision"]["at"]
    status, found = await env.decide(agent, request, "undo", decided_at=at)
    assert (status, _incus(env, agent)[3]) == (409, 20)
    assert "the machine uses 12 GiB now" in found["error"]["message"]


async def test_nothing_else_ends_a_request_during_its_approval(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The approval changed Incus and did not save yet. A denial, a withdrawal and the
    expiry wait for it, and then the request is approved."""
    agent = await _own(env)
    request = await _ask(env, agent, memory_mib=2048)
    write, others = env.machine.write_limits, list[asyncio.Task[Any]]()
    requests = env.machine.requests
    assert requests is not None

    async def overlap(*args: Any) -> None:
        await write(*args)
        ident = request["id"]
        env.clock.shift = timedelta(days=30)
        ends: list[Any] = [
            env.decisions.deny(agent.id, ident, person=None, note=None),
            requests.withdraw(agent.id, ident),
            requests.expire(),
        ]
        others.extend(asyncio.create_task(end) for end in ends)
        lock: Any = env.machine._agent_lock(agent.id)
        await wait_until(lambda: len(lock._waiters or ()) == len(ends))

    monkeypatch.setattr(env.machine, "write_limits", overlap)
    status, found = await _approve(env, agent, request)
    assert (status, found["state"]) == (200, "approved")
    denied, withdrawn, expired = await asyncio.gather(*others, return_exceptions=True)
    assert [getattr(e, "code", e) for e in (denied, withdrawn)] == ["conflict"] * 2
    assert expired == 0
    assert _incus(env, agent)[0] == "2048MiB"


async def test_a_decision_keeps_an_earlier_change_that_failed(env: Env) -> None:
    """Incus refuses the memory that a person set. An approval of processes does not
    hide this fault, and also a later edit of the processes counts."""

    async def edit(**limits: int) -> None:
        current = await env.current(agent)
        data = current.definition.to_data()
        data["machine"]["limits"].update(limits)
        new = AgentDefinition.from_json(json.dumps(data))
        await env.h.agents.update(agent.id, new, current.version)
        await env.machine.converge(agent.id)

    agent = await _own(env)
    await edit(processes=500)
    env.fake.refused_config = {"limits.memory"}
    await edit(memory_mib=768)
    request = await _ask(env, agent, processes=3000)
    assert (await _approve(env, agent, request))[0] == 200
    assert _incus(env, agent)[::2] == ("1228MiB", "3000")
    assert agent.id in env.machine._limit_faults
    await edit(processes=500)
    env.fake.refused_config = set()
    await env.machine.converge(agent.id)
    assert _incus(env, agent)[::2] == ("768MiB", "500")


async def test_an_undo_gives_the_old_limits_back(env: Env) -> None:
    agent = await _own(env)
    before = _incus(env, agent)
    request = await _ask(env, agent, memory_mib=2048, processes=3000)
    _, found = await _approve(env, agent, request)
    assert _incus(env, agent) == ("2048MiB", before[1], "3000", before[3])
    await _use(env, agent, 600)
    await env.items(agent)
    at = found["decision"]["at"]
    status, found = await env.decide(agent, request, "undo", decided_at=at)
    assert status == 200, found
    assert _incus(env, agent) == before
    assert await _definition(env, agent) == {
        "memory_mib": 1024,
        "cpus": 1,
        "disk_gib": 10,
        "processes": 2000,
    }
    assert found["undos"][0]["taken_back"] == [
        "Memory: 2048 to 1228 MiB",
        "Processes: 3000 to 2000 processes",
    ]
    # The agent hears that it has less.
    _, inbox = await env.call(agent, "GET", "/inbox")
    [wake] = [i for i in inbox["items"] if i["data"].get("event") == "limits_changed"]
    assert wake["data"]["data"]["changes"][0] == "Memory: 2048 to 1228 MiB"
    # No later converge brings the approved value back.
    await env.machine.converge(agent.id)
    assert _incus(env, agent) == before
