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
from hagent_app.agents.component import DefinitionChecker
from hagent_app.agents.definition import MachineLimits, fill_new_agent
from hagent_app.agents.models import DefinitionInvalidError
from hagent_app.agents.service import AgentService
from hagent_app.agents.store import parse_definition
from hagent_app.common.egress_hosts import PYPI_HOSTS
from hagent_app.http.server import HttpServer
from hagent_app.machine.allowlist import ForbiddenConfigError, check_exec
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.journal import AGENT_UNITS, command, source_of
from hagent_app.machine.lifecycle import machine_name
from hagent_app.machine.limits import budget_errors, effective, limit_errors
from hagent_app.skills import store as skill_store
from hagent_app.skills.format import compose_skill
from hagent_app.skills.service import SkillLibrary
from hagent_app.skills.store import SkillSource
from helpers.agents import definition
from helpers.images import Files, file_server
from helpers.other_kind import other_kind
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
    checker = DefinitionChecker(None)
    checker.kind_checks["machine"] = env.machine.limit_errors
    service = AgentService(env.h.db, env.h.agents._events, checker)
    agents = _Agents(service)
    env.machine.type_budget = lambda: 2.0
    http = HttpServer(host="127.0.0.1", port=0)
    async with file_server() as files:
        assert env.machine.images is not None
        env.machine.images.fetcher = files.fetcher()
        env.machine.default_image = lambda: files.address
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


async def test_new_agent_is_unavailable_after_an_incus_start_fault(api: Api) -> None:
    env = api.env
    assert env.fake is not None
    # Restart the same component so the HTTP routes keep their binding.
    await env.machine.stop()
    env.fake.list_error = True
    await env.machine.start(env.ctx)
    env.fake.list_error = False

    status, body = await api.get("/api/machine/new")
    assert status == 503
    assert body["error"]["code"] == "harness_unavailable"
    assert env.machine.images is None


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


def test_a_limit_issue_has_its_exact_value_limit_and_kind() -> None:
    config = MachineConfig(memory_mib=1024, cpu_percent=100, disk_gib=10)
    definition_data = _machine_definition(
        machine={"limits": {"memory_mib": 4096, "cpus": 2, "disk_gib": 50}},
        budget={"daily_usd": 2.001},
    )
    definition = AgentDefinition.from_json(json.dumps(definition_data))
    assert limit_errors(definition, config) == [
        {
            "loc": ["machine", "limits", "memory_mib"],
            "msg": "the memory is at most 1024 MiB (machine settings)",
            "type": "limit_above_setting",
            "ctx": {"value": 4096, "limit": 1024, "kind": "machine"},
        },
        {
            "loc": ["machine", "limits", "cpus"],
            "msg": "the CPU time is at most 1 CPUs (machine settings)",
            "type": "limit_above_setting",
            "ctx": {"value": 2, "limit": 1.0, "kind": "machine"},
        },
        {
            "loc": ["machine", "limits", "disk_gib"],
            "msg": "the disk is at most 10 GiB (machine settings)",
            "type": "limit_above_setting",
            "ctx": {"value": 50, "limit": 10, "kind": "machine"},
        },
    ]
    assert budget_errors(definition, 2.0) == [
        {
            "loc": ["budget", "daily_usd"],
            "msg": (
                "the daily budget is at most 2.00 USD, the daily budget of all"
                " machine agents together (settings)"
            ),
            "type": "limit_above_setting",
            "ctx": {"value": 2.001, "limit": 2.0, "kind": "machine"},
        }
    ]


async def test_the_defaults_of_a_new_machine_agent(api: Api) -> None:
    status, body = await api.get("/api/machine/new")
    assert status == 200
    assert body["limits"]["memory_mib"] == 1024
    assert body["limits"]["cpus"] == 1
    assert body["limits"]["disk_gib"] == 10
    assert body["limits"]["max"]["daily_usd"] == 2.0
    assert body["skills"] == []


def test_a_kind_without_machine_fields_takes_no_limits() -> None:
    with other_kind() as kind, pytest.raises(ValueError, match=r"machine\.limits"):
        data = definition(kind=kind, machine={"limits": {"memory_mib": 512}})
        AgentDefinition.from_json(json.dumps(data))


# -------------------------------------------------------- skills (AC 4)


async def test_the_default_skills_reach_hagent_skills(api: Api) -> None:
    env = api.env
    library = SkillLibrary(env.h.db)
    assert env.machine._metadata is not None
    env.machine._metadata._skills = lambda: library
    env.machine._skills = lambda: library
    doc = compose_skill("energy-tariffs", "Reads tariffs.", "Plan cheap runs.")
    await env.h.db.run(
        lambda c: skill_store.create_skill(
            c, doc, owner_agent_id=None, source=SkillSource("operator"), author=None
        )
    )
    env.machine.default_skills = lambda: ("energy-tariffs", "not-installed")

    status, new = await api.get("/api/machine/new")
    assert status == 200
    assert [s["name"] for s in new["skills"]] == ["energy-tariffs"]

    status, body = await api.post(
        "/api/machine/agents", {"definition": _machine_definition()}
    )
    assert status == 201, body
    agent = await env.h.agents.get(body["id"])
    assert [s.name for s in agent.definition.skills] == ["energy-tariffs"]
    await wait_until(lambda: _status(env, agent.id) == "Running")
    skill = env.root / "meta" / f"hagent-{agent.id}" / "skills" / "energy-tariffs"
    await wait_until((skill / "SKILL.md").exists)
    assert "Plan cheap runs." in (skill / "SKILL.md").read_text()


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


def test_a_lowered_setting_clamps_the_limits_of_a_saved_definition() -> None:
    """Review I7 M2: the operator lowers a setting after the save of a
    definition; the machine gets the setting."""
    config = MachineConfig(memory_mib=512, cpu_percent=50, disk_gib=4)
    limits = MachineLimits(memory_mib=768, cpus=1, disk_gib=8)
    found = effective(config, limits)
    assert (found.memory_mib, found.cpu_percent, found.disk_gib) == (512, 50, 4)


# -------------------------------------------------- the egress and the log


def test_only_a_new_agent_gets_the_hosts_of_pypi() -> None:
    raw = _machine_definition()
    assert fill_new_agent(raw)["machine"]["egress"] == list(PYPI_HOSTS)
    removed = {**raw, "machine": {"egress": []}}
    assert fill_new_agent(removed) == removed
    kept = fill_new_agent({**raw, "machine": {"notify_critical": True}})["machine"]
    assert kept == {"notify_critical": True, "egress": list(PYPI_HOSTS)}
    # A stored definition with no field, from an older app, gets no host.
    assert parse_definition(AgentDefinition(**raw).to_json()).machine.egress == ()


def test_the_log_of_the_agent_has_each_agent_unit() -> None:
    sent = command("info", 5, 14, None, "agent")
    assert sent[-3:] == tuple(f"_SYSTEMD_UNIT={u}" for u in AGENT_UNITS)
    check_exec(sent)
    # The agent of a published image, and of the machines before TASK-264.2.
    for unit in ("agentd", "hagent-agent", "hagent-template-agent"):
        assert source_of(f"{unit}.service") == "agent"
    assert source_of("hagent-template.service") == "hagent-template"
    with pytest.raises(ForbiddenConfigError):
        check_exec([*sent, "_SYSTEMD_UNIT=a.service"])
