"""TASK-301: an agent asks for a larger machine, and a person decides.

The test plays the agent over its UNIX socket, the person over the management API and
Incus with the fake. The rule: no call of an agent changes a limit in Incus."""

from __future__ import annotations

from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.lifecycle import machine_name
from hagent_app.machine.limit_grants import read_writes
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


async def test_a_person_sees_the_numbers_and_approves(env: Env) -> None:
    agent = await _own(env)
    await _use(env, agent, 900)
    await _use(env, agent, 1100, kills=2)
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
    assert (row["host_total"], row["host_free"]) == (32 * 1024, 20 * 1024)
    assert (row["all_limits"], row["over_host"]) == (2048, False)
    assert card["machine"]["memory_kills_day"] == 2
    starts = env.fake.writes()
    status, found = await env.decide(agent, request, "approve", note="Fine")
    assert status == 200, found
    assert (found["state"], found["not_applied"]) == ("approved", [])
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
    status, found = await env.decide(agent, request, "approve", subset=subset)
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
    from datetime import timedelta  # noqa: PLC0415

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
    status, found = await env.decide(agent, request, "approve")
    assert (status, found["error"]["code"]) == (409, "conflict")
    assert _incus(env, agent)[0] == "1228MiB"
    # Up to the setting works, and so does all of it after a new setting.
    _settings(env, memory_mib=8192)
    status, found = await env.decide(agent, request, "approve")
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


async def test_the_same_request_gives_the_open_one(env: Env) -> None:
    agent = await _own(env)
    first = await _ask(env, agent, memory_mib=8192)
    again = await _ask(env, agent, 200, memory_mib=8192)
    assert (again["id"], again["needs_setting"]) == (first["id"], {"memory_mib": 4096})


async def test_a_fault_of_incus_loses_no_approval(env: Env) -> None:
    agent = await _own(env)
    request = await _ask(env, agent, memory_mib=2048)
    env.fake.refused_config = {"limits.memory"}
    status, found = await env.decide(agent, request, "approve")
    assert (status, found["state"]) == (200, "approved")
    # The card does not say that it is done.
    assert found["not_applied"] == ["memory_mib"]
    assert _incus(env, agent)[0] == "1228MiB"
    env.fake.refused_config = set()
    await env.machine.settle_limits(agent.id)
    assert _incus(env, agent)[0] == "2048MiB"
    _, page = await env.manage(agent, "GET", "/requests?state=all")
    assert page["requests"][0]["not_applied"] == []


async def test_an_approval_writes_also_when_the_definition_is_equal(env: Env) -> None:
    """The definition has 2048 MiB, and a person lowered the machine in Incus."""
    _settings(env, memory_mib=4096)
    agent = await env.agent(machine={"limits": {"memory_mib": 2048}})
    _instance(env, agent)["config"]["limits.memory"] = "1228MiB"
    version = (await env.current(agent)).version
    request = await _ask(env, agent, memory_mib=2048)
    status, found = await env.decide(agent, request, "approve")
    assert (status, found["state"]) == (200, "approved")
    assert (await env.current(agent)).version == version
    assert _incus(env, agent)[0] == "2048MiB"
    # And the undo gives back the value that Incus had.
    await _use(env, agent, 300)
    status, found = await env.decide(
        agent, request, "undo", decided_at=found["decision"]["at"]
    )
    assert status == 200, found
    assert _incus(env, agent)[0] == "1228MiB"
    assert (await _definition(env, agent))["memory_mib"] == 2048


async def test_an_undo_gives_the_old_limits_back(env: Env) -> None:
    agent = await _own(env)
    before = _incus(env, agent)
    request = await _ask(env, agent, memory_mib=2048, processes=3000)
    _, found = await env.decide(agent, request, "approve")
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
    assert not await env.h.db.run(lambda c: read_writes(c, agent.id))


@pytest.mark.parametrize("known", [True, False])
async def test_an_undo_never_goes_below_the_use(env: Env, known: bool) -> None:
    agent = await _own(env)
    request = await _ask(env, agent, memory_mib=2048)
    _, found = await env.decide(agent, request, "approve")
    if known:
        await _use(env, agent, 1500)
    status, error = await env.decide(
        agent, request, "undo", decided_at=found["decision"]["at"]
    )
    assert (status, error["error"]["code"]) == (409, "conflict")
    text = "uses 1500 MiB" if known else "does not know the use"
    assert text in error["error"]["message"]
    assert _incus(env, agent)[0] == "2048MiB"


async def test_no_request_while_incus_does_not_answer(env: Env) -> None:
    agent = await _own(env)
    env.fake.instance_error = True
    found = await _ask(env, agent, 409, memory_mib=2048)
    assert "cannot read the limits" in found["error"]["message"]


async def test_the_card_warns_when_all_limits_are_above_the_host(env: Env) -> None:
    env.fake.host["memory"]["total"] = 4096 * MIB
    agent = await _own(env)
    await env.agent(machine={"limits": {"memory_mib": 3000}})
    await _ask(env, agent, memory_mib=2048)
    _, page = await env.manage(agent, "GET", "/requests?state=open")
    [row] = page["requests"][0]["machine"]["limits"]
    assert (row["all_limits"], row["host_total"]) == (5048, 4096)
    assert row["over_host"] is True
    # It is a warning. The person can still approve.
    assert page["requests"][0]["grant"] is not None


async def test_the_operator_sees_the_memory_kills(env: Env) -> None:
    agent = await _own(env)
    await _use(env, agent, 900)
    assert "memory_kills" not in {
        p.code for p in await env.machine.problems(agent, waiting=False)
    }
    await _use(env, agent, 900, kills=3)
    found = {p.code: p for p in await env.machine.problems(agent, waiting=False)}
    assert "stopped 3 processes" in found["memory_kills"].message
    assert "1228 MiB" in found["memory_kills"].message
    assert found["memory_kills"].since is not None


def test_the_settings_of_this_file_are_real_fields() -> None:
    names = {"memory_mib", "cpu_percent", "disk_gib", "processes"}
    assert names <= set(MachineConfig.__dataclass_fields__)
