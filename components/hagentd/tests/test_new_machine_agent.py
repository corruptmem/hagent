"""TASK-210.30 and TASK-264.2: the create of a machine agent: the limits, the
default skills, the budget and the egress hosts. ``test_machine_images.py``
has the tests of the image.

The machine is the fake Incus, and a local server publishes the image.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest
from aiohttp import ClientSession
from hagent_app.agents import AgentDefinition
from hagent_app.agents.api import AgentsApi
from hagent_app.agents.component import DefinitionChecker
from hagent_app.agents.definition import fill_new_agent
from hagent_app.agents.models import DefinitionInvalidError
from hagent_app.agents.service import AgentService
from hagent_app.agents.store import parse_definition
from hagent_app.http.server import HttpServer
from hagent_app.machine.lifecycle import machine_name
from helpers.agents import definition
from helpers.images import Files, file_server
from helpers.wait import wait_until
from test_machine_harness import Env, _env, _status

if TYPE_CHECKING:
    from hagent_app.app import AppContext


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async for item in _env(tmp_path, available=True):
        yield item


class _Agents:
    """The parts of the agents component that the create route reads."""

    def __init__(self, service: AgentService) -> None:
        self._service = service

    def service(self) -> AgentService:
        return self._service

    def agent_json(self, agent: Any) -> dict[str, Any]:
        return {"id": agent.id, "name": agent.name}


@dataclass
class Api:
    env: Env
    session: ClientSession
    files: Files
    agents: Any = None

    async def post(self, path: str, body: Any) -> tuple[int, dict[str, Any]]:
        async with self.session.post(path, json=body) as response:
            return response.status, await response.json()

    async def get(self, path: str) -> tuple[int, dict[str, Any]]:
        async with self.session.get(path) as response:
            return response.status, await response.json()


@pytest.fixture
async def api(env: Env) -> AsyncIterator[Api]:
    checker = DefinitionChecker()
    checker.kind_checks["machine"] = env.machine.limit_errors
    service = AgentService(env.h.db, env.h.agents._events, checker)
    agents = _Agents(service)
    env.machine.type_budget = lambda: 2.0
    http = HttpServer(host="127.0.0.1", port=0)
    async with file_server() as files:
        assert env.machine.images is not None
        env.machine.images.fetcher = files.fetcher()
        env.machine.default_image = lambda: files.address
        agents_api = AgentsApi(lambda: service)
        http.add_routes(agents_api.routes())
        http.add_routes(env.machine.routes())
        http.add_routes(env.machine.new_agent_api(cast("Any", agents)).routes())
        await http.start(cast("AppContext", None))
        try:
            async with ClientSession(f"http://127.0.0.1:{http.port}") as session:
                yield Api(env, session, files, agents)
        finally:
            await http.stop()


def _machine_definition(**changes: Any) -> dict[str, Any]:
    return definition(kind="machine", name="Energy planner", **changes)


# ------------------------------------------------------- limits (AC 3)


async def test_limits_set_at_creation_apply_to_the_machine(api: Api) -> None:
    status, body = await api.post(
        "/api/machine/agents",
        {
            "definition": _machine_definition(
                machine={"limits": {"memory_mib": 512, "cpus": 0.5, "disk_gib": 4}},
                budget={"daily_usd": 0.25},
            ),
        },
    )
    assert status == 201, body
    env = api.env
    assert env.fake is not None
    agent_id = body["id"]
    await wait_until(lambda: _status(env, agent_id) == "Running")
    machines = env.machine._machines()
    found = env.fake.instances[machine_name(machines.config, agent_id)]
    assert found["config"]["limits.memory"] == "512MiB"
    assert found["config"]["limits.cpu.allowance"] == "50ms/100ms"
    size = machines.config.root_size_bytes(disk_gib=4, image_mib=1)
    assert found["devices"]["root"]["size"] == f"{size}B"

    # A later change of the limits applies to the machine that runs.
    agent = await env.h.agents.get(agent_id)
    data = agent.definition.to_data()
    data["machine"]["limits"] = {"memory_mib": 768, "cpus": None, "disk_gib": None}
    await env.h.agents.update(agent_id, AgentDefinition.from_json(json.dumps(data)))
    await wait_until(lambda: found["config"]["limits.memory"] == "768MiB")
    assert found["config"]["limits.cpu.allowance"] == "100ms/100ms"
    default = machines.config.root_size_bytes()
    assert found["devices"]["root"]["size"] == f"{default}B"


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"machine": {"limits": {"memory_mib": 4096}}}, "memory_mib"),
        ({"machine": {"limits": {"cpus": 2}}}, "cpus"),
        ({"machine": {"limits": {"disk_gib": 50}}}, "disk_gib"),
        ({"budget": {"daily_usd": 5}}, "daily_usd"),
    ],
)
async def test_limits_above_the_settings_are_refused_by_the_app(
    api: Api, changes: dict[str, Any], field: str
) -> None:
    status, body = await api.post(
        "/api/machine/agents",
        {"definition": _machine_definition(**changes)},
    )
    assert status == 422, body
    details = json.dumps(body)
    assert "limit_above_setting" in details
    assert field in details
    assert await api.env.h.agents.list_agents() == []


# -------------------------------------------------------- skills (AC 4)


# ------------------------------------------- review fixes (I6, I7, N2)


async def test_the_budget_is_checked_at_each_save(api: Api) -> None:
    """Review N2: an update cannot set a daily budget above the budget of all
    machine agents, as the create cannot."""
    status, body = await api.post(
        "/api/machine/agents",
        {"definition": _machine_definition()},
    )
    assert status == 201, body
    service = api.agents.service()
    agent = await service.get(body["id"])
    data = agent.definition.to_data()
    data["budget"] = {**data["budget"], "daily_usd": 5}
    with pytest.raises(DefinitionInvalidError) as found:
        await service.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    assert "limit_above_setting" in json.dumps(found.value.details)
    data["budget"]["daily_usd"] = 1.5
    await service.update(agent.id, AgentDefinition.from_json(json.dumps(data)))


# -------------------------------------------------- the egress and the log


def test_only_a_new_agent_gets_the_standard_list() -> None:
    """TASK-321: as a switch, never as a copy of the hosts."""
    raw = _machine_definition()
    filled = fill_new_agent({**raw, "machine": {"notify_critical": True}})["machine"]
    assert filled == {"notify_critical": True, "egress_standard": True}
    choices: list[dict[str, Any]] = [{"egress": []}, {"egress_standard": False}]
    for chosen in choices:
        body = {**raw, "machine": chosen}
        assert fill_new_agent(body) == body
    # A stored definition with no field, from an older app, has the switch off, and
    # its data stays the same.
    stored = parse_definition(AgentDefinition(**raw).to_json())
    assert not stored.machine.egress_standard
    assert "egress_standard" not in stored.to_data()["machine"]


async def test_a_copy_keeps_the_switch_of_its_source(api: Api) -> None:
    for switch in (True, False):
        source = await api.env.h.agent(
            kind="machine", machine={"egress_standard": switch}
        )
        copy = await api.agents.service().copy(source.id, None)
        assert copy.definition.machine.egress_standard is switch
