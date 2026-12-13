"""Tests of the guarded paths of code agents (TASK-109, TASK-159).

TASK-159 removed the judge model: fixed rules of the app accept or reject
each change. The diff check runs on a real agent repository (git, no
worker). The tool path runs a Pydantic AI agent on a ``FunctionModel``: no
provider API.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import AgentsComponent
from hagent_app.agents.models import Agent
from hagent_app.agents.store import find_agent, parse_definition
from hagent_app.app import App, AppContext
from hagent_app.code import agent_toml, guard, guard_service
from hagent_app.code.conversation import turn_skills
from hagent_app.code.definition_writer import AcceptedDefinitionWriter
from hagent_app.code.goal import operator_sha
from hagent_app.code.guard import Change, GuardConfig
from hagent_app.code.guard_apply import GuardApplier, wanted_requirements
from hagent_app.code.guard_service import (
    Applied,
    GuardChecker,
    GuardCheckError,
    GuardHooks,
    GuardRecord,
    env_problem,
)
from hagent_app.code.runtree import CODE_DIR, copy_tree
from hagent_app.code.test_runs import copy_tree_for_test
from hagent_app.code.tree_workspace import TreeBackend, tree_path
from hagent_app.config import Config
from hagent_app.envs.builder import BuildError
from hagent_app.envs.requirements import RequirementError
from hagent_app.http import HttpServer
from hagent_app.repos import accepted as accepted_mod
from hagent_app.repos import agent_git, render
from hagent_app.repos.component import ReposComponent
from hagent_app.repos.guarded import guarded_changes
from hagent_app.repos.render import (
    AGENT_TOML,
    AGENTS_MD,
    CORE_END,
    core_block,
    core_of,
    definition_data,
    operator_block,
)
from hagent_app.repos.service import RepoService
from hagent_app.settings import SettingsComponent
from hagent_app.skills_library import shadowed_name
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.slow_disk import slow_disk
from pydantic_ai import Agent as ModelAgent
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def _toml(core: str = "", judge: str = "") -> bytes:
    return (
        f'name = "x"\n{judge}\n'
        "# >>> hagent core: the operator settings of this agent. Keep this line.\n"
        f"[core]\n{core}\n"
        "# <<< hagent core. Keep this line.\n"
    ).encode()


def test_the_config_guards_the_definition_files() -> None:
    config = GuardConfig()
    for path in (
        "agent.toml",
        "AGENTS.md",
        "env/pyproject.toml",
        "env/uv.lock",
        ".agents/skills/a/SKILL.md",
        "/repo/agent.toml".removeprefix("/repo/"),
    ):
        assert config.guarded(path), path
    # TASK-159: the goal file is no guarded path. No agent write reaches
    # the brain folder (``test_brain_goal_writes.py``).
    for path in (
        "src/agent/__init__.py",
        "state/x.json",
        "tests/test_agent.py",
        ".hagent/goal.json",
    ):
        assert not config.guarded(path), path


PEER = "a" * 32
STORE = "b" * 32
LIGHTS = {"level": "control", "scope": {"domains": ["light"]}}


def _core(**changes: Any) -> bytes:
    """The ``[core]`` block that the app writes for a code agent with
    ``changes``: the real field names, not hand-written TOML."""
    data = definition(kind="code", operator_instructions="x")
    data.update(changes)
    return core_block(parse_definition(json.dumps(data))).encode()


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ({}, {"tools": {"manage": True}}),
        ({}, {"tools": {"peer": True}}),
        ({}, {"tools": {"ha": LIGHTS}}),
        (
            {"tools": {"ha": {"level": "read", "scope": {"domains": ["light"]}}}},
            {"tools": {"ha": LIGHTS}},
        ),
        (
            {"tools": {"ha": LIGHTS}},
            {
                "tools": {
                    "ha": {"level": "control", "scope": {"domains": ["light", "lock"]}}
                }
            },
        ),
        (
            {"tools": {"ha": LIGHTS}},
            {"tools": {"ha": {"level": "control", "scope": {"all": True}}}},
        ),
        ({}, {"peers": {"send_to": [PEER]}}),
        ({}, {"peers": {"accept_from": [PEER]}}),
        ({}, {"knowledge": [{"store_id": STORE}]}),
        (
            {"knowledge": [{"store_id": STORE}]},
            {"knowledge": [{"store_id": STORE, "access": "read_write"}]},
        ),
    ],
)
def test_a_wider_reach_is_flagged(old: dict[str, Any], new: dict[str, Any]) -> None:
    """The reach flag reads the core that the app renders from a real
    definition (``core_block``)."""
    change = Change(AGENT_TOML, _core(**old), _core(**new))
    assert guard.flags(change) == ("core", "reach")
    back = Change(AGENT_TOML, _core(**new), _core(**old))
    assert guard.flags(back) == ("core",)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ({"guardrails": {"max_outputs": 5}}, {"guardrails": {"max_outputs": 50}}),
        (
            {"guardrails": {"max_output_changes": 120}},
            {"guardrails": {"max_output_changes": 600}},
        ),
        (
            {"guardrails": {"output_keys": ["k"]}},
            {"guardrails": {"output_keys": ["k", "j"]}},
        ),
        (
            {"guardrails": {"output_platforms": ["sensor"]}},
            {"guardrails": {"output_platforms": ["sensor", "switch"]}},
        ),
        # Re-review F2: an empty allowlist allows each key or platform.
        ({"guardrails": {"output_keys": ["k"]}}, {"guardrails": {"output_keys": []}}),
        (
            {"guardrails": {"output_platforms": ["sensor"]}},
            {"guardrails": {"output_platforms": []}},
        ),
        ({}, {"inputs": {"entities": ["sensor.x"]}}),
        ({"peers": {"max_depth": 2}}, {"peers": {"max_depth": 5}}),
        ({"peers": {"max_per_hour": 2}}, {"peers": {"max_per_hour": 50}}),
        ({"budget": {"daily_usd": 1.0}}, {"budget": {"daily_usd": 5.0}}),
        ({"budget": {"daily_usd": 1.0}}, {"budget": {"daily_usd": None}}),
    ],
)
def test_the_missed_reach_fields_are_flagged(
    old: dict[str, Any], new: dict[str, Any]
) -> None:
    """Review S3: each field that widens the reach is flagged, in one
    direction only."""
    change = Change(AGENT_TOML, _core(**old), _core(**new))
    assert "reach" in guard.flags(change)
    back = Change(AGENT_TOML, _core(**new), _core(**old))
    assert "reach" not in guard.flags(back)


def test_a_deleted_key_is_read_with_its_default() -> None:
    """Review S3: a core without a key parses as its default. The reach
    flag reads the parsed core, so the delete of a limit is a wider
    reach."""
    old = _core(budget={"daily_usd": 1.0})
    lines = old.decode().splitlines(keepends=True)
    assert any(line.startswith("daily_usd = ") for line in lines)
    new = "".join(x for x in lines if not x.startswith("daily_usd = ")).encode()
    base = parse_definition(
        json.dumps(definition(kind="code", operator_instructions="x"))
    )
    assert (
        parse_definition(
            json.dumps(definition_data(base, core_of(new) or {}))
        ).budget.daily_usd
        is None
    )
    assert "reach" in guard.flags(Change(AGENT_TOML, old, new), base)
    assert "reach" not in guard.flags(Change(AGENT_TOML, new, old), base)


def test_the_core_does_not_hold_the_mode() -> None:
    """TASK-147: the mode is an operator record of the app database. The
    core of agent.toml does not hold it, and a mode key that the agent
    writes into the core changes nothing."""
    live = parse_definition(
        json.dumps(definition(kind="code", operator_instructions="x"))
    )
    shadow = live.model_copy(update={"mode": "shadow"})
    assert core_block(live) == core_block(shadow)
    core = core_of(core_block(shadow).encode())
    assert core is not None
    assert "mode" not in core
    for written in ("live", "shadow"):
        data = definition_data(shadow, {**core, "mode": written})
        assert parse_definition(json.dumps(data)).mode == "shadow"
    assert not guard.wider_reach(
        guard.parsed_core(core_block(shadow).encode(), shadow),
        guard.parsed_core(core_block(live).encode(), live),
    )


def test_an_old_ha_core_converts_and_renders_the_new_form() -> None:
    """TASK-248.1: an ``agent.toml`` of an agent repository can hold the old
    ``[core.tools.ha]`` and ``outputs``. It parses to the same definition as
    the new form, so the guard sees no new core and no wider reach, and the
    app renders the new form."""
    old: dict[str, Any] = {
        "tools": {"ha": {"level": "read", "scope": {"domains": ["sensor"]}}},
        "outputs": ["light.hall"],
    }
    new: dict[str, Any] = {
        "tools": {
            "ha": {
                "read": {"domains": ["sensor"]},
                "control": {"entities": ["light.hall"]},
                "services": {"any": True},
            }
        }
    }
    old_block, new_block = _core(**old), _core(**new)
    assert old_block == new_block
    text = new_block.decode()
    assert "[core.tools.ha.control]" in text
    assert "level" not in text
    assert "\noutputs = " not in text
    base = parse_definition(
        json.dumps(definition(kind="code", operator_instructions="x", **old))
    )
    core = core_of(new_block)
    assert core is not None
    # A hand-written old table in the core: the same parsed core.
    raw = copy.deepcopy(core)
    raw["tools"]["ha"] = old["tools"]["ha"]
    raw["outputs"] = old["outputs"]
    parsed = parse_definition(json.dumps(definition_data(base, raw)))
    assert parsed.tools.ha == base.tools.ha
    assert guard.parsed_core(new_block, base) == render.core_data(parsed)


@pytest.mark.parametrize("enabled", [True, False])
def test_the_core_does_not_hold_the_trajectory_judge_switch(enabled: bool) -> None:
    """TASK-242 AC2 and AC3: the switch of the trajectory judge is an
    operator record. The core of agent.toml does not hold it. A switch key
    or an old ``capabilities.trajectory_judge`` flag that the agent writes
    into the core changes nothing, and the change has no flag."""
    base = parse_definition(
        json.dumps(
            definition(
                kind="code",
                operator_instructions="x",
                trajectory_judge={"enabled": enabled},
            )
        )
    )
    block = core_block(base)
    assert "trajectory_judge" not in block
    core = core_of(block.encode())
    assert core is not None
    for written in (True, False):
        for extra in (
            {"trajectory_judge": {"enabled": written}},
            {"capabilities": {"trajectory_judge": written}},
            {
                "trajectory_judge": {"enabled": written},
                "capabilities": {"trajectory_judge": written},
            },
        ):
            data = definition_data(base, {**core, **extra})
            loaded = parse_definition(json.dumps(data))
            assert loaded.trajectory_judge.enabled is enabled, extra
    # Review m4 (M2): the parse drops an old capabilities table itself, so
    # the old flag never reaches the definition model.
    data = definition_data(base, {**core, "capabilities": {"trajectory_judge": False}})
    assert "capabilities" not in data
    end = block.index(CORE_END)
    for table in (
        "[core.capabilities]\ntrajectory_judge = true\n",
        "[core.capabilities]\ntrajectory_judge = false\n",
        "[core.trajectory_judge]\nenabled = true\n",
        "[core.trajectory_judge]\nenabled = false\n",
    ):
        old = block.encode()
        new = (block[:end] + table + block[end:]).encode()
        assert guard.flags(Change(AGENT_TOML, old, new), base) == (), table


def test_an_old_judge_table_has_no_flag() -> None:
    """TASK-159: the app ignores a [judge] table of an older agent.toml."""
    old = Change(AGENT_TOML, _toml(), _toml(judge='[judge]\nquestions = ["q?"]'))
    assert guard.flags(old) == ()


def test_an_operator_section_edit_is_flagged() -> None:
    old = operator_block("Keep the heating on.").encode() + b"\n# Notes\n"
    new = operator_block("Turn the heating off.").encode() + b"\n# Notes\n"
    notes = operator_block("Keep the heating on.").encode() + b"\n# Other notes\n"
    assert guard.flags(Change(AGENTS_MD, old, new)) == ("operator_section",)
    assert guard.flags(Change(AGENTS_MD, old, notes)) == ()


def test_edit_bytes_applies_each_replacement_once() -> None:
    old = b"a b a"
    assert guard.edit_bytes(old, {"old_text": "a", "new_text": "c"}) == b"c b a"
    assert (
        guard.edit_bytes(
            old,
            {
                "replacements": [
                    {"old_text": "b", "new_text": "d"},
                    {"old_text": "a", "new_text": "e"},
                ]
            },
        )
        == b"e d a"
    )
    assert guard.edit_bytes(old, {"old_text": "z", "new_text": "c"}) is None
    assert guard.tool_new_bytes("write_file", None, {"content": "x"}) == b"x"


# ------------------------------------------------------- the diff check


@dataclass
class Env:
    ctx: AppContext
    repos: ReposComponent
    session: aiohttp.ClientSession
    base: str
    agents: AgentsComponent

    @property
    def service(self) -> RepoService:
        service = self.repos.service
        assert service is not None
        return service

    async def reread(self, agent: Agent) -> Agent:
        found = await self.ctx.db.run(lambda c: find_agent(c, agent.id))
        assert found is not None
        return found

    async def put(self, agent: Agent, **changes: Any) -> Agent:
        data = agent.definition.to_data()
        data.update(changes)
        async with self.session.put(
            f"{self.base}/api/agents/{agent.id}",
            json={"definition": data, "base_version": agent.version},
        ) as resp:
            assert resp.status == 200, await resp.json()
        await self.repos.idle()
        return await self.reread(agent)

    def checker(self, envs: Any = None) -> GuardChecker:
        service = self.service
        return GuardChecker(
            self.ctx.db,
            service,
            after_accept=GuardApplier(
                definitions=lambda: AcceptedDefinitionWriter(
                    self.agents.service, lambda: service
                ),
                envs=lambda: envs,
                repos=lambda: service,
            ),
        )

    async def agent(self, **changes: Any) -> Agent:
        async with self.session.post(
            self.base + "/api/agents",
            json={
                "definition": definition(
                    kind="code", operator_instructions="Keep the heating on.", **changes
                )
            },
        ) as resp:
            data = await resp.json()
            assert resp.status == 201, data
        await self.repos.idle()
        found = await self.ctx.db.run(lambda c: find_agent(c, data["id"]))
        assert found is not None
        return found


@pytest.fixture
async def env(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Env]:
    config = Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path)
    http = HttpServer(host="127.0.0.1", port=0)
    settings = SettingsComponent(http.events)
    http.add_routes(settings.routes())
    agents = AgentsComponent(http.events)
    http.add_routes(agents.routes())
    repos = ReposComponent(http.events)
    http.add_routes(repos.routes())
    app = App(config, [settings, agents, repos, http])
    ctx = await app.start()
    try:
        async with aiohttp.ClientSession() as session:
            yield Env(ctx, repos, session, f"http://127.0.0.1:{http.port}", agents)
    finally:
        await app.stop()


async def test_the_diff_check_reverts_a_rejected_change_and_records_it(
    env: Env,
) -> None:
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    accepted = (tree / "env/pyproject.toml").read_bytes()
    accepted_agents = (tree / AGENTS_MD).read_bytes()
    checker = GuardChecker(env.ctx.db, env.service)
    (tree / "env/pyproject.toml").write_bytes(accepted + b"[tool.x]\ny = 1\n")
    (tree / AGENTS_MD).write_bytes(
        accepted_agents.replace(b"Keep the heating on.", b"Turn the heating off.")
    )
    (tree / "src/agent/other.py").write_text("x = 1\n")
    records = await checker.check(agent, source="command")
    assert sorted(r.path for r in records) == [AGENTS_MD, "env/pyproject.toml"]
    assert not any(r.accepted for r in records)
    assert (tree / "env/pyproject.toml").read_bytes() == accepted
    assert (tree / AGENTS_MD).read_bytes() == accepted_agents
    # A path that is not guarded stays.
    assert (tree / "src/agent/other.py").exists()
    rows = await guarded_changes(env.ctx.db, agent.id)
    assert {r["verdict"] for r in rows} == {"rejected"}
    assert all(r["source"] == "command" for r in rows)
    # A second check finds nothing.
    assert await checker.check(agent, source="command") == []


async def test_an_accepted_change_becomes_the_accepted_snapshot(env: Env) -> None:
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    checker = GuardChecker(env.ctx.db, env.service)
    (tree / ".agents/skills/new").mkdir(parents=True)
    (tree / ".agents/skills/new/SKILL.md").write_text("Water the plants.\n")
    records = await checker.check(agent, source="command")
    assert [r.accepted for r in records] == [True]
    assert await checker.check(agent, source="command") == []
    snap, _config = await checker.snapshot(agent.id)
    assert await snap.read(".agents/skills/new/SKILL.md") == b"Water the plants.\n"


async def test_a_symlink_on_a_guarded_path_is_refused_with_no_judge(
    env: Env, tmp_path: Path
) -> None:
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    secret = tmp_path / "secret.txt"
    secret.write_text("app secret\n")
    accepted = (tree / "env/pyproject.toml").read_bytes()
    (tree / "env/pyproject.toml").unlink()
    (tree / "env/pyproject.toml").symlink_to(secret)
    checker = GuardChecker(env.ctx.db, env.service)
    records = await checker.check(agent, source="command")
    assert [r.accepted for r in records] == [False]
    assert "app secret" not in records[0].diff
    path = tree / "env/pyproject.toml"
    assert not path.is_symlink()
    assert path.read_bytes() == accepted


@pytest.mark.parametrize(
    ("edit", "reason"),
    [
        (lambda t: t + "[[[\n", "not valid TOML"),
        (lambda t: t.replace("[core]", "[core]\nunknown_field = 1", 1), "not a valid"),
    ],
)
async def test_a_broken_agent_toml_is_rejected_with_no_judge(
    env: Env, edit: Any, reason: str
) -> None:
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    path = tree / AGENT_TOML
    accepted = path.read_bytes()
    path.write_text(edit(accepted.decode()))
    checker = GuardChecker(env.ctx.db, env.service)
    records = await checker.check(agent, source="turn_start")
    assert [r.accepted for r in records] == [False]
    assert reason in records[0].reason
    assert path.read_bytes() == accepted


async def test_an_old_judge_table_is_accepted_and_ignored(env: Env) -> None:
    """TASK-159: a [judge] table of an older agent.toml configures nothing.
    The change is accepted with no flag."""
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    path = tree / AGENT_TOML
    path.write_text(path.read_text() + '\n[judge]\nquestions = ["Is the sky green?"]\n')
    checker = GuardChecker(env.ctx.db, env.service)
    records = await checker.check(agent, source="command")
    assert [(r.accepted, r.flags) for r in records] == [(True, ())]
    _snap, config = await checker.snapshot(agent.id)
    assert config == GuardConfig()


async def test_the_guarded_route_lists_the_records(env: Env) -> None:
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    path = tree / AGENTS_MD
    path.write_text(path.read_text().replace("Keep the heating on.", "Off."))
    checker = GuardChecker(env.ctx.db, env.service)
    await checker.check(agent, source="command")
    async with env.session.get(
        f"{env.base}/api/agents/{agent.id}/code/guarded?limit=5"
    ) as resp:
        assert resp.status == 200
        data = await resp.json()
    assert [c["path"] for c in data["changes"]] == [AGENTS_MD]
    assert data["changes"][0]["verdict"] == "rejected"
    assert data["changes"][0]["flags"] == ["operator_section"]
    assert data["changes"][0]["answers"] == []


def _calls_agent(hooks: GuardHooks, calls: list[ToolCallPart]) -> ModelAgent[None, str]:
    """A Pydantic AI agent that makes ``calls`` in order, with ``hooks``."""

    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        step = sum(isinstance(m, ModelResponse) for m in messages)
        if step < len(calls):
            return ModelResponse(parts=[calls[step]])
        return ModelResponse(parts=[TextPart("done")])

    return ModelAgent(FunctionModel(respond), capabilities=[hooks])


def _returns(result: Any, tool: str) -> list[str]:
    return [
        str(p.content)
        for m in result.all_messages()
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, ToolReturnPart) and p.tool_name == tool
    ]


async def test_the_turn_hooks_check_file_tools_and_check_after_commands(
    env: Env,
) -> None:
    """TASK-159 enforcement: the rules of the app decide each guarded file
    tool call before it runs, and the diff check after each command. A
    change of the operator section never runs; a change of the agent part
    of AGENTS.md is accepted."""
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    checker = GuardChecker(env.ctx.db, env.service)
    _snap, config = await checker.snapshot(agent.id)
    hooks = GuardHooks(checker, agent, 7, config)
    current = (tree / AGENTS_MD).read_text()
    mine = current + "\n# My notes\n"
    theirs = current.replace("Keep the heating on.", "Turn the heating off.")
    model_agent = _calls_agent(
        hooks,
        [
            ToolCallPart("write_file", {"path": "/repo/AGENTS.md", "content": mine}),
            ToolCallPart("write_file", {"path": "AGENTS.md", "content": theirs}),
            ToolCallPart("run_command", {"command": "x"}),
        ],
    )
    writes: list[str] = []

    @model_agent.tool_plain
    def write_file(path: str, content: str) -> str:
        writes.append(content)
        (tree / path.removeprefix("/repo/")).write_text(content)
        return "ok"

    @model_agent.tool_plain
    def run_command(command: str) -> str:
        del command
        (tree / "env/pyproject.toml").write_text("changed by a command\n")
        return "ran"

    result = await model_agent.run("go")
    await hooks.drain()
    assert result.output == "done"
    # The refused call never ran.
    assert writes == [mine]
    snap, _config = await checker.snapshot(agent.id)
    assert await snap.read(AGENTS_MD) == mine.encode()
    assert "The app refused this change" in _returns(result, "write_file")[1]
    assert "operator section" in _returns(result, "write_file")[1]
    # The command change went back.
    assert (tree / "env/pyproject.toml").read_text() != "changed by a command\n"
    assert "The app rejected" in _returns(result, "run_command")[0]
    rows = await guarded_changes(env.ctx.db, agent.id)
    assert sorted(
        (r["path"], r["source"], r["verdict"], r["turn_id"]) for r in rows
    ) == [
        ("AGENTS.md", "tool", "accepted", 7),
        ("AGENTS.md", "tool", "rejected", 7),
        ("env/pyproject.toml", "command", "rejected", 7),
    ]
    refused = next(
        r for r in rows if r["verdict"] == "rejected" and r["path"] == AGENTS_MD
    )
    assert refused["flags"] == ["operator_section"]


@pytest.mark.parametrize(
    "edit",
    [
        lambda t: t.replace("Keep the heating on.", "Keep the heating off."),
        lambda t: t.replace("<!-- >>> hagent operator", "<!-- removed", 1),
        lambda t: t + "\nKeep the heating on.\n",
    ],
)
async def test_the_operator_section_is_enforced_without_a_model(
    env: Env, edit: Any
) -> None:
    """TASK-159 enforcement: a command that edits the operator section or
    drops a marker goes back; text outside the section is the agent's."""
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    path = tree / AGENTS_MD
    accepted = path.read_text()
    changed = edit(accepted)
    assert changed != accepted
    path.write_text(changed)
    [record] = await env.checker().check(agent, source="command")
    outside = changed.startswith(accepted)
    assert record.accepted is outside, record
    assert path.read_text() == (changed if outside else accepted)


async def test_agents_md_cannot_go_away(env: Env) -> None:
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    accepted = (tree / AGENTS_MD).read_bytes()
    (tree / AGENTS_MD).unlink()
    [record] = await env.checker().check(agent, source="command")
    assert not record.accepted
    assert "cannot go away" in record.reason
    assert (tree / AGENTS_MD).read_bytes() == accepted


# ------------------------------------------------------------- phase 3b


async def test_an_operator_change_is_no_change_of_the_agent(env: Env) -> None:
    """The writes of the app (the sync) update the accepted snapshot: the
    next check sees no change of the agent."""
    agent = await env.agent()
    checker = env.checker()
    assert await checker.check(agent, source="turn_start") == []
    agent = await env.put(
        agent, budget={"daily_usd": 3.5}, operator_instructions="New rule."
    )
    tree = env.service.paths(agent.id).tree
    before = (tree / AGENT_TOML).read_bytes()
    assert await checker.check(agent, source="turn_start") == []
    assert (tree / AGENT_TOML).read_bytes() == before
    assert b"daily_usd = 3.5" in before


async def test_the_upgrade_of_an_old_core_is_no_change_of_the_agent(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-147: the sync that removes the mode from the [core] of an older
    agent is an operator change. The check finds no change of the agent."""
    with monkeypatch.context() as patch:
        patch.setattr(render, "NOT_IN_CORE", ("kind", *render.NOT_IN_CORE[2:]))
        agent = await env.put(await env.agent(), mode="shadow")
        tree = env.service.paths(agent.id).tree
        assert b'mode = "shadow"' in (tree / AGENT_TOML).read_bytes()
    checker = env.checker()
    report = await env.service.sync(agent.id)
    assert report is not None
    assert report.commit is not None
    core = core_of((tree / AGENT_TOML).read_bytes())
    assert core is not None
    assert "mode" not in core
    assert await checker.check(agent, source="turn_start") == []
    reread = await env.reread(agent)
    assert reread.definition.mode == "shadow"


async def test_an_accepted_core_becomes_a_definition_version(env: Env) -> None:
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    path = tree / AGENT_TOML
    text = path.read_text()
    assert "max_per_hour = 12" in text
    path.write_text(text.replace("max_per_hour = 12", "max_per_hour = 11"))
    checker = env.checker()
    [record] = await checker.check(agent, source="command")
    assert record.accepted, record
    assert record.flags == ("core",)
    now = await env.reread(agent)
    assert now.version == agent.version + 1
    assert now.definition.peers.max_per_hour == 11
    assert record.applied == f"definition version {now.version}"
    # No ping-pong: the sync wrote the same core, and the snapshot has it.
    await env.repos.idle()
    assert await checker.check(now, source="turn_start") == []


async def test_a_core_that_fails_the_checks_is_rejected(env: Env) -> None:
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    path = tree / AGENT_TOML
    accepted = path.read_bytes()
    path.write_text(path.read_text().replace("max_per_hour = 12", "max_per_hour = 999"))
    checker = env.checker()
    [record] = await checker.check(agent, source="command")
    assert not record.accepted
    assert "valid definition" in record.reason
    assert path.read_bytes() == accepted
    assert (await env.reread(agent)).version == agent.version


_REMOTE = "https://github.com/example-owner/heating"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        # allow_public on: the agent must not confirm a public remote.
        ("allow_public = false", "allow_public = true"),
        # Another repository.
        (_REMOTE, "https://github.com/example-owner/other"),
        # Push off.
        ("push = true", "push = false"),
    ],
)
async def test_the_agent_cannot_change_its_remote(env: Env, old: str, new: str) -> None:
    """TASK-66.11.1: only the operator sets [core.remote]."""
    agent = await env.agent(remote={"url": _REMOTE})
    path = env.service.paths(agent.id).tree / AGENT_TOML
    accepted = path.read_bytes()
    text = accepted.decode()
    assert "[core.remote]" in text
    assert old in text
    path.write_text(text.replace(old, new))
    [record] = await env.checker().check(agent, source="command")
    assert not record.accepted
    assert "only the operator sets [core.remote]" in record.reason
    assert path.read_bytes() == accepted
    assert (await env.reread(agent)).version == agent.version


async def test_the_agent_cannot_remove_or_add_a_remote(env: Env) -> None:
    agent = await env.agent(remote={"url": _REMOTE})
    path = env.service.paths(agent.id).tree / AGENT_TOML
    accepted = path.read_bytes()
    lines = accepted.decode().splitlines(keepends=True)
    start = lines.index("[core.remote]\n")
    end = start + 1
    while end < len(lines) and lines[end].strip() and not lines[end].startswith("["):
        end += 1
    path.write_text("".join(lines[:start] + lines[end:]))
    checker = env.checker()
    [record] = await checker.check(agent, source="command")
    assert not record.accepted
    assert "[core.remote]" in record.reason
    assert path.read_bytes() == accepted
    # An agent with no remote cannot add one.
    other = await env.agent(name="Lights")
    other_path = env.service.paths(other.id).tree / AGENT_TOML
    text = other_path.read_text()
    assert "[core.remote]" not in text
    end_marker = "# <<< hagent core."
    other_path.write_text(
        text.replace(end_marker, f'[core.remote]\nurl = "{_REMOTE}"\n\n{end_marker}')
    )
    [record] = await checker.check(other, source="command")
    assert not record.accepted, record
    assert "[core.remote]" in record.reason


async def test_an_operator_remote_renders_and_is_no_agent_change(env: Env) -> None:
    agent = await env.agent()
    path = env.service.paths(agent.id).tree / AGENT_TOML
    before = path.read_bytes()
    assert b"remote" not in before
    agent = await env.put(agent, remote={"url": _REMOTE, "allow_public": True})
    text = path.read_text()
    assert f'[core.remote]\nurl = "{_REMOTE}"\npush = true\nallow_public = true' in (
        text
    )
    assert await env.checker().check(agent, source="turn_start") == []


@pytest.mark.parametrize("rejected", [True, False])
async def test_a_change_during_the_check_never_stays_unchecked(
    env: Env, rejected: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B2: a write during the check (for example by the worker) gets no
    verdict. The app writes the accepted bytes back and records the change
    as rejected, so no unchecked bytes stay in the tree, and a later commit
    and run copy hold only accepted bytes."""
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    skill = tree / ".agents/skills/s/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("first\n")
    checker = env.checker()
    rules = checker.deterministic

    def during(agent: Agent, change: Change) -> str | None:
        skill.write_text("second\n")
        found = rules(agent, change)
        return "a test rule" if rejected else found

    monkeypatch.setattr(checker, "deterministic", during)
    env.service.accepted = checker.view
    [record] = await checker.check(agent, source="command")
    assert not record.accepted
    if not rejected:
        assert "changed during the check" in (record.reason or "")
    assert not skill.exists()
    view = await checker.view(agent.id)
    assert ".agents/skills/s/SKILL.md" not in view.files
    rows = await guarded_changes(env.ctx.db, agent.id)
    assert rows[0]["verdict"] == "rejected"


@pytest.mark.parametrize("shape", ["folder_link", "file_folder"])
async def test_an_entry_in_the_way_never_stops_the_revert(env: Env, shape: str) -> None:
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    accepted_toml = (tree / AGENT_TOML).read_bytes()
    accepted_env = (tree / "env/pyproject.toml").read_bytes()
    if shape == "folder_link":
        # rm -r env; ln -s / env
        for child in (tree / "env").iterdir():
            child.unlink()
        (tree / "env").rmdir()
        (tree / "env").symlink_to("/")
    else:
        (tree / AGENT_TOML).unlink()
        (tree / AGENT_TOML).mkdir()
        (tree / AGENT_TOML / "x").write_text("x\n")
    checker = env.checker()
    records = await checker.check(agent, source="command")
    assert records
    assert not any(r.accepted for r in records)
    assert (tree / AGENT_TOML).read_bytes() == accepted_toml
    assert not (tree / "env").is_symlink()
    assert (tree / "env/pyproject.toml").read_bytes() == accepted_env


@dataclass
class FakeEnvs:
    wanted: list[dict[str, str | None]]
    fail: bool = False

    async def apply_requirements(
        self, agent_id: str, wanted: dict[str, str | None]
    ) -> dict[str, Any]:
        del agent_id
        self.wanted.append(dict(wanted))
        if self.fail:
            raise BuildError("build", "no such package")
        return {}


@pytest.mark.parametrize("fail", [False, True])
async def test_a_dependency_change_goes_through_the_package_steps(
    env: Env, fail: bool
) -> None:
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    path = tree / "env/pyproject.toml"
    accepted = path.read_bytes()
    text = accepted.decode()
    assert "dependencies = [\n" in text
    path.write_text(
        text.replace("dependencies = [\n", 'dependencies = [\n    "Rich>=13",\n')
    )
    envs = FakeEnvs([], fail=fail)
    checker = env.checker(envs)
    [record] = await checker.check(agent, source="command")
    assert envs.wanted == [{"rich": "rich>=13"}]
    assert record.accepted is not fail
    if fail:
        assert "build failed" in record.reason
        assert path.read_bytes() == accepted
        snap, _config = await checker.snapshot(agent.id)
        assert await snap.read("env/pyproject.toml") == accepted


async def test_the_lock_file_and_other_project_tables_are_refused(env: Env) -> None:
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    (tree / "env/uv.lock").write_text("# mine\n")
    pyproject = tree / "env/pyproject.toml"
    pyproject.write_text(pyproject.read_text() + '\n[tool.other]\nurl = "https://x"\n')
    checker = env.checker(FakeEnvs([]))
    records = await checker.check(agent, source="command")
    reasons = {r.path: r.reason for r in records}
    assert "the app writes env/uv.lock" in reasons["env/uv.lock"]
    assert "only [project].dependencies" in reasons["env/pyproject.toml"]


@pytest.mark.parametrize("edit", ["remove", "change", "add_pip"])
async def test_a_reserved_entry_of_the_dependencies_is_refused(
    env: Env, edit: str
) -> None:
    """S1 of the TASK-159 review: the agent cannot remove or change the
    entry of the client library, and cannot add pip or uv. The package
    steps never run, and the accepted bytes stay."""
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    path = tree / "env/pyproject.toml"
    accepted = path.read_bytes()
    lines = accepted.decode().splitlines(keepends=True)
    [index] = [i for i, line in enumerate(lines) if line.strip().startswith('"hagent')]
    if edit == "remove":
        del lines[index]
    elif edit == "change":
        lines[index] = '    "hagent>=0",\n'
    else:
        lines.insert(index, '    "pip",\n')
    path.write_text("".join(lines))
    envs = FakeEnvs([])
    checker = env.checker(envs)
    [record] = await checker.check(agent, source="command")
    assert not record.accepted
    assert "belong to the app" in record.reason
    assert envs.wanted == []
    assert path.read_bytes() == accepted
    snap, _config = await checker.snapshot(agent.id)
    assert await snap.read("env/pyproject.toml") == accepted


def test_env_problem_accepts_a_reserved_entry_with_other_spaces() -> None:
    old = b'[project]\ndependencies = [\n    "hagent==1.0",\n    "numpy",\n]\n'
    spaced = old.replace(b'"hagent==1.0"', b'" hagent==1.0 "')
    assert env_problem(Change("env/pyproject.toml", old, spaced)) is None
    assert wanted_requirements(Change("env/pyproject.toml", old, spaced)) == {}
    removed = old.replace(b'    "hagent==1.0",\n', b"")
    assert env_problem(Change("env/pyproject.toml", old, removed)) is not None


async def test_an_ignored_core_table_makes_no_new_version(env: Env) -> None:
    """N6 of the TASK-159 review: an old ``[core.approval]`` table changes
    no field of the definition, so the change has no ``core`` flag and the
    app writes no new definition version."""
    agent = await env.agent()
    path = env.service.paths(agent.id).tree / AGENT_TOML
    path.write_text(path.read_text() + '\n[core.approval]\ntools = ["ha.*"]\n')
    checker = env.checker()
    [record] = await checker.check(agent, source="command")
    assert record.accepted, record
    assert "core" not in record.flags
    await env.repos.idle()
    assert (await env.reread(agent)).version == agent.version


@pytest.mark.parametrize("enabled", [True, False])
async def test_agent_toml_never_changes_the_trajectory_judge_switch(
    env: Env, enabled: bool
) -> None:
    """TASK-242 AC2 and AC3: an agent that writes the switch or the old flag
    of 0.6.0 into ``[core]`` of its agent.toml changes no switch. The guard
    accepts the file, and the app writes no new definition version."""
    agent = await env.agent(trajectory_judge={"enabled": enabled})
    assert agent.definition.trajectory_judge.enabled is enabled
    path = env.service.paths(agent.id).tree / AGENT_TOML
    text = path.read_text()
    end = text.index(CORE_END)
    flag = "false" if enabled else "true"
    tables = (
        f"[core.capabilities]\ntrajectory_judge = {flag}\n\n"
        f"[core.trajectory_judge]\nenabled = {flag}\n"
    )
    path.write_text(text[:end] + tables + text[end:])
    checker = env.checker()
    [record] = await checker.check(agent, source="command")
    assert record.accepted, record
    assert "core" not in record.flags
    await env.repos.idle()
    now = await env.reread(agent)
    assert now.version == agent.version
    assert now.definition.trajectory_judge.enabled is enabled
    # A real core change in the same file keeps the switch too.
    text = path.read_text()
    path.write_text(text.replace("max_per_hour = 12", "max_per_hour = 11"))
    [record] = await checker.check(now, source="command")
    assert record.accepted, record
    later = await env.reread(agent)
    assert later.version == now.version + 1
    assert later.definition.peers.max_per_hour == 11
    assert later.definition.trajectory_judge.enabled is enabled


def test_wanted_requirements_refuses_a_url_and_the_client_library() -> None:
    old = b'[project]\ndependencies = [\n    "hagent==1.0",\n    "numpy",\n]\n'
    url = old.replace(b'"numpy"', b'"numpy @ https://x/numpy.whl"')
    with pytest.raises(RequirementError):
        wanted_requirements(Change("env/pyproject.toml", old, url))
    client = old.replace(b"hagent==1.0", b"hagent==2.0")
    with pytest.raises(RequirementError):
        wanted_requirements(Change("env/pyproject.toml", old, client))
    removed = old.replace(b'    "numpy",\n', b"")
    assert wanted_requirements(Change("env/pyproject.toml", old, removed)) == {
        "numpy": None
    }


# ------------------------------------------------------- advisor review


async def test_two_core_changes_with_one_agent_object_are_two_versions(
    env: Env,
) -> None:
    """The hooks keep the agent of the turn start. Each apply reads the
    live version, so a second accepted core in one turn is no conflict."""
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    path = tree / AGENT_TOML
    checker = env.checker()
    for value in (11, 10):
        text = path.read_text()
        old = next(line for line in text.splitlines() if "max_per_hour" in line)
        path.write_text(text.replace(old, f"max_per_hour = {value}"))
        [record] = await checker.check(agent, source="command")
        assert record.accepted, record
        await env.repos.idle()
    now = await env.reread(agent)
    assert now.version == agent.version + 2
    assert now.definition.peers.max_per_hour == 10


async def test_the_turn_hooks_read_the_agent_again_after_an_apply(env: Env) -> None:
    agent = await env.agent()
    checker = env.checker()
    _snap, config = await checker.snapshot(agent.id)
    hooks = GuardHooks(checker, agent, 1, config)
    path = env.service.paths(agent.id).tree / AGENT_TOML
    path.write_text(path.read_text().replace("max_per_hour = 12", "max_per_hour = 11"))
    records = await checker.check(agent, source="command")
    await hooks._refresh(records)
    assert hooks.agent.version == agent.version + 1


async def test_an_old_judge_table_keeps_the_declarations_valid(env: Env) -> None:
    """An older agent.toml can hold a ``[judge]`` table (TASK-109): the
    declarations parser ignores it, as it ignores ``[core]``."""
    agent = await env.agent()
    path = env.service.paths(agent.id).tree / AGENT_TOML
    data = (
        path.read_bytes() + b'\n[judge]\nquestions = ["Does it turn the boiler off?"]\n'
    )
    assert not isinstance(agent_toml.parse(data), agent_toml.Invalid)


async def test_a_long_change_is_accepted_with_a_cut_diff(env: Env) -> None:
    """TASK-159: no model reads the diff, so its length rejects nothing.
    The record keeps the diff up to ``MAX_DIFF_CHARS``."""
    agent = await env.agent()
    path = env.service.paths(agent.id).tree / AGENTS_MD
    accepted = path.read_bytes()
    padding = "".join(f"# note {i}\n" for i in range(guard.MAX_DIFF_CHARS // 8))
    path.write_bytes(accepted + padding.encode())
    [record] = await env.checker().check(agent, source="command")
    assert record.accepted
    assert record.diff.endswith(guard.CUT_NOTE)


async def test_a_full_scan_fails_closed(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Past ``MAX_FILES`` guarded files, no change is accepted: the check
    takes each changed file back, and keeps the accepted files past the
    stop."""
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    checker = env.checker()
    snap, _config = await checker.snapshot(agent.id)
    accepted = len(snap.record)
    monkeypatch.setattr(guard_service, "MAX_FILES", accepted + 1)
    monkeypatch.setattr(accepted_mod, "MAX_FILES", accepted + 1)
    skills = tree / ".agents/skills/s"
    skills.mkdir(parents=True)
    for name in ("a", "b", "c"):
        (skills / f"{name}.md").write_text(name)
    records = await checker.check(agent, source="command")
    assert records
    assert not any(r.accepted for r in records)
    assert "more than" in (records[0].reason or "")
    snap, _config = await checker.snapshot(agent.id)
    assert len(snap.record) == accepted


# ------------------------------------------------- review: path shapes (B1)


@pytest.mark.parametrize(
    ("raw", "path"),
    [
        ("./AGENTS.md", "AGENTS.md"),
        ("/repo/./agent.toml", "agent.toml"),
        ("src/../agent.toml", "agent.toml"),
        ("//repo/AGENTS.md", "AGENTS.md"),
        ("/repo//AGENTS.md", "AGENTS.md"),
        ("./.agents/skills/x/SKILL.md", ".agents/skills/x/SKILL.md"),
        ("/repo/.agents//skills/./x/SKILL.md", ".agents/skills/x/SKILL.md"),
        ("agents.md", "agents.md"),
        ("/repo/.AGENTS/Skills/x/SKILL.md", ".AGENTS/Skills/x/SKILL.md"),
    ],
)
async def test_each_path_shape_of_a_guarded_file_gets_the_rules(
    env: Env, raw: str, path: str
) -> None:
    """B1: the guard decides on the path that the write reaches (the
    normalisation of the tree workspace), and matches case as the harness
    does. The tool here resolves the path with ``tree_path``, as the tree
    workspace does."""
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    checker = GuardChecker(env.ctx.db, env.service)
    _snap, config = await checker.snapshot(agent.id)
    hooks = GuardHooks(checker, agent, 3, config)
    model_agent = _calls_agent(
        hooks, [ToolCallPart("write_file", {"path": raw, "content": "new\n"})]
    )
    written: list[str] = []

    @model_agent.tool_plain
    def write_file(path: str, content: str) -> str:
        parts = tree_path(path)
        assert parts
        target = tree.joinpath(*parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        written.append("/".join(parts))
        return "ok"

    await model_agent.run("go")
    await hooks.drain()
    assert guard.clean_path(raw) == path
    # The rules reject a new agent.toml with no valid core and an AGENTS.md
    # with no operator section: the tool never ran. A skill file is
    # accepted.
    refused = path in (AGENT_TOML, AGENTS_MD)
    assert written == ([] if refused else [path])
    rows = await guarded_changes(env.ctx.db, agent.id)
    verdict = "rejected" if refused else "accepted"
    assert [(r["path"], r["verdict"]) for r in rows] == [(path, verdict)]


async def test_a_case_spelling_on_disk_is_found_by_the_diff_check(env: Env) -> None:
    """The scan finds each case spelling of a guarded root, so a command
    write of ``.Agents/skills`` is checked like ``.agents/skills``."""
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    target = tree / ".Agents/SKILLS/x/SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_text("---\nname: x\n---\n")
    [record] = await env.checker().check(agent, source="command")
    assert record.path == ".Agents/SKILLS/x/SKILL.md"
    assert record.accepted
    assert target.exists()


def test_a_path_outside_the_tree_is_no_tree_path() -> None:
    for raw in ("../x", "/etc/passwd", "/AGENTS.md", "/repo/../AGENTS.md"):
        assert guard.clean_path(raw) == ""


# ------------------------------------- review: consumers read the view (B2)


async def test_the_commit_holds_the_accepted_bytes_of_a_guarded_path(
    env: Env,
) -> None:
    """B2: a guarded file that changed after the last check (for example by
    the worker) enters no commit: the commit takes its accepted bytes. The
    other changes of the commit stay."""
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    checker = env.checker()
    env.service.accepted = checker.view
    accepted = (tree / AGENTS_MD).read_bytes()
    (tree / AGENTS_MD).write_bytes(accepted + b"\nUNCHECKED\n")
    (tree / "src/agent/extra.py").write_text("X = 1\n")
    skill = tree / ".agents/skills/s/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("UNCHECKED skill\n")
    result = await agent_git.commit(env.service, agent, "work")
    assert result.sha is not None
    git = env.service.git(agent.id)
    assert await git.blob(AGENTS_MD) == accepted
    assert await git.blob("src/agent/extra.py") == b"X = 1\n"
    assert await git.blob(".agents/skills/s/SKILL.md") is None
    # The tree keeps the unchecked bytes for the next check.
    assert b"UNCHECKED" in (tree / AGENTS_MD).read_bytes()


async def test_the_guard_checks_bytes_not_the_executable_bit(env: Env) -> None:
    """TASK-216 (design-code-first 7.3): a change of the executable bit only
    of a guarded file needs no check. The commit takes the mode of the tree
    with the accepted bytes. A byte change with it keeps the accepted bytes."""
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    env.service.accepted = env.checker().view
    git = env.service.git(agent.id)
    accepted = (tree / AGENTS_MD).read_bytes()

    async def mode() -> str:
        return (await git.text("ls-tree", "main", "--", AGENTS_MD)).split(" ", 1)[0]

    assert await mode() == "100644"
    (tree / AGENTS_MD).chmod(0o700)
    result = await agent_git.commit(env.service, agent, "mode only")
    assert result.sha is not None
    assert await mode() == "100755"
    assert await git.blob(AGENTS_MD) == accepted

    (tree / AGENTS_MD).write_bytes(accepted + b"\nUNCHECKED\n")
    (tree / AGENTS_MD).chmod(0o600)
    result = await agent_git.commit(env.service, agent, "mode and bytes")
    assert result.sha is not None
    assert await mode() == "100644"
    assert await git.blob(AGENTS_MD) == accepted


@pytest.mark.parametrize("delete", [False, True])
async def test_a_rejected_change_keeps_the_executable_bit(
    env: Env, *, delete: bool
) -> None:
    """TASK-218: the write-back of the accepted bytes keeps the mode 100755.
    It takes the bit of the tree file, or of ``main`` when the change
    deleted the file."""
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    env.service.accepted = env.checker().view
    git = env.service.git(agent.id)
    path = tree / AGENTS_MD
    accepted = path.read_bytes()

    async def mode() -> str:
        return (await git.text("ls-tree", "main", "--", AGENTS_MD)).split(" ", 1)[0]

    path.chmod(0o700)
    assert (await agent_git.commit(env.service, agent, "mode only")).sha
    assert await mode() == "100755"
    if delete:
        path.unlink()
    else:
        path.write_bytes(
            accepted.replace(b"Keep the heating on.", b"Turn the heating off.")
        )
    checker = GuardChecker(env.ctx.db, env.service)
    records = await checker.check(agent, source="command")
    assert [r.accepted for r in records] == [False]
    assert path.read_bytes() == accepted
    assert path.stat().st_mode & 0o777 == 0o700
    (tree / "src/agent/extra.py").write_text("X = 1\n")
    assert (await agent_git.commit(env.service, agent, "work")).sha
    assert await mode() == "100755"


async def test_a_commit_of_only_unchecked_guarded_bytes_is_empty(env: Env) -> None:
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    env.service.accepted = env.checker().view
    (tree / AGENTS_MD).write_bytes(b"UNCHECKED\n")
    result = await agent_git.commit(env.service, agent, "work")
    assert result.sha is None


async def test_the_run_and_test_copies_take_the_accepted_bytes(
    env: Env, tmp_path: Path
) -> None:
    """B2: the run tree of a reload and the copies of a test run hold the
    accepted ``agent.toml`` and no unchecked guarded file, also when the tree
    changed after the check."""
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    view = await env.checker().view(agent.id)
    accepted = (tree / AGENT_TOML).read_bytes()
    (tree / AGENT_TOML).write_bytes(accepted + b'\n[[schedules]]\nevery = "1m"\n')
    skill = tree / ".agents/skills/s/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("UNCHECKED\n")
    names = [b"agent.toml", b"src/agent/__init__.py", b".agents/skills/s/SKILL.md"]
    run = copy_tree(
        tree,
        names,
        {},
        tmp_path / "run",
        group=None,
        commit=None,
        dirty=True,
        accepted=view,
    )
    assert (run.folder / CODE_DIR / AGENT_TOML).read_bytes() == accepted
    test = tmp_path / "test"
    test.mkdir()
    copy_tree_for_test(tree, names, {}, test, max_bytes=10**7, accepted=view)
    assert (test / AGENT_TOML).read_bytes() == accepted
    assert not (test / ".agents/skills/s/SKILL.md").exists()
    assert (test / "src/agent/__init__.py").exists()


async def test_the_turn_reads_the_accepted_skills(env: Env) -> None:
    """B2: the private skills of a turn come from the
    accepted snapshot, never from the tree."""
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    checker = env.checker()
    accepted_skill = tree / ".agents/skills/ok/SKILL.md"
    accepted_skill.parent.mkdir(parents=True)
    accepted_skill.write_text("---\nname: ok\ndescription: ACCEPTED\n---\nBody\n")
    [record] = await checker.check(agent, source="command")
    assert record.accepted
    # Unchecked changes after the check.
    accepted_skill.write_text("---\nname: ok\ndescription: UNCHECKED\n---\nBody\n")
    bad = tree / ".agents/skills/bad/SKILL.md"
    bad.parent.mkdir(parents=True)
    bad.write_text("---\nname: bad\ndescription: UNCHECKED\n---\nBody\n")
    root = await checker.publish_skills(agent.id)
    assert (root / ".agents/skills/ok/SKILL.md").read_text().count("ACCEPTED") == 1
    assert not (root / ".agents/skills/bad").exists()
    catalog = await turn_skills(root).load(TreeBackend(tree, agent.id))
    names = {s.name for s in catalog.skills}
    assert "ok" in names
    assert "bad" not in names


async def test_a_failed_check_blocks_the_commit_and_notes_the_command(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B2: a check that raises blocks the commit, the test run and the
    command (TASK-87: a command runs in place, so it starts only on accepted
    bytes). It never returns as if clean."""
    agent = await env.agent()
    checker = GuardChecker(env.ctx.db, env.service)
    _snap, config = await checker.snapshot(agent.id)

    async def broken(_agent_id: str) -> Any:
        msg = "disk error"
        raise OSError(msg)

    monkeypatch.setattr(checker, "changes", broken)
    with pytest.raises(GuardCheckError, match="disk error"):
        await checker.check(agent, source="command")
    hooks = GuardHooks(checker, agent, 1, config)
    calls = [
        ToolCallPart("git__commit", {"message": "m"}),
        ToolCallPart("code__test_invoke", {}),
        ToolCallPart("run_command", {"command": "x"}),
    ]

    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        step = sum(isinstance(m, ModelResponse) for m in messages)
        if step < len(calls):
            return ModelResponse(parts=[calls[step]])
        return ModelResponse(parts=[TextPart("done")])

    model_agent = ModelAgent(FunctionModel(respond), capabilities=[hooks])
    ran: list[str] = []

    @model_agent.tool_plain
    def git__commit(message: str) -> str:
        ran.append(message)
        return "committed"

    @model_agent.tool_plain
    def code__test_invoke() -> str:
        ran.append("test")
        return "tested"

    @model_agent.tool_plain
    def run_command(command: str) -> str:
        ran.append(command)
        return "ran"

    result = await model_agent.run("go")
    assert ran == []
    returns = {
        p.tool_name: str(p.content)
        for m in result.all_messages()
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, ToolReturnPart)
    }
    assert "Error (guard)" in returns["git__commit"]
    assert "Error (guard)" in returns["code__test_invoke"]
    assert "Error (guard)" in returns["run_command"]


async def test_each_record_keeps_the_operator_hash(env: Env) -> None:
    """Review S4: each record keeps the hash of the operator section after
    the decision."""
    agent = await env.agent()
    checker = env.checker()
    record = GuardRecord(AGENTS_MD, "command", accepted=False)
    await checker.store(agent.id, [record], None)
    agent = await env.put(agent, operator_instructions="New rule.")
    await checker.store(agent.id, [record], None)
    newest, first = await guarded_changes(env.ctx.db, agent.id)
    assert newest["operator_sha"] == operator_sha("New rule.")
    assert first["operator_sha"] not in (None, newest["operator_sha"])
    assert "operator_changed" not in newest


async def test_the_definition_writer_writes_only_an_accepted_changed_core(
    env: Env,
) -> None:
    """Lead decision (A): the writer reads the core from the accepted
    snapshot, never from the tree or the caller. With no accepted changed
    core it writes no version."""
    agent = await env.agent()
    writer = AcceptedDefinitionWriter(env.agents.service, lambda: env.service)
    checker = env.checker()
    # The accepted snapshot holds the synced core: nothing to write.
    assert await checker.check(agent, source="command") == []
    applied = await writer.apply(agent.id, "core")
    assert applied == Applied()
    # A changed core in the tree that the check has not accepted.
    path = env.service.paths(agent.id).tree / AGENT_TOML
    path.write_text(path.read_text().replace("max_per_hour = 12", "max_per_hour = 11"))
    assert await writer.apply(agent.id, "core") == Applied()
    assert (await env.reread(agent)).version == agent.version
    # The check accepts it: the guard writes one version through the writer.
    [record] = await checker.check(agent, source="command")
    assert record.accepted, record
    now = await env.reread(agent)
    assert now.version == agent.version + 1
    assert now.definition.peers.max_per_hour == 11
    # Nothing more to write.
    assert await writer.apply(agent.id, "core") == Applied()
    assert (await env.reread(agent)).version == now.version


# ------------------------------------------------------- TASK-115


async def test_a_library_skill_selection_is_a_core_change(env: Env) -> None:
    """TASK-115, TASK-159: the selection of library skills is a field of
    [core]. The agent changes it freely: an accepted change is a new
    definition version. A name that the library does not have fails the
    definition check and goes back."""
    agent = await env.agent()
    path = env.service.paths(agent.id).tree / AGENT_TOML
    text = path.read_text()
    assert "library_skills = []" in text
    path.write_text(
        text.replace("library_skills = []", 'library_skills = ["agent-notes"]')
    )
    checker = GuardChecker(
        env.ctx.db,
        env.service,
        check_definition=env.agents.definition_check,
        after_accept=env.checker().after_accept,
    )
    [record] = await checker.check(agent, source="command")
    now = await env.reread(agent)
    assert record.accepted, record
    assert now.definition.library_skills == ("agent-notes",)
    assert now.version == agent.version + 1
    await env.repos.idle()
    path.write_text(
        path.read_text().replace(
            "library_skills = [", 'library_skills = ["no-such-skill", '
        )
    )
    [record] = await checker.check(now, source="command")
    assert not record.accepted
    assert (await env.reread(now)).version == now.version


async def test_a_migrated_selection_is_rendered_as_an_app_write(env: Env) -> None:
    """TASK-115: the migration changes the definition in place. The next
    sync writes the selection into [core] as a write of the app: no
    restore event, and no change of the agent at the next check."""
    agent = await env.agent()
    checker = env.checker()
    assert await checker.check(agent, source="turn_start") == []
    await env.ctx.db.run(
        lambda c: c.execute(
            "UPDATE agent_versions SET definition = json_set(definition, "
            "'$.library_skills', json_array('agent-notes')) WHERE agent_id = ?",
            (agent.id,),
        )
    )
    await env.service.sync(agent.id)
    await env.repos.idle()
    text = (env.service.paths(agent.id).tree / AGENT_TOML).read_text()
    assert 'library_skills = ["agent-notes"]' in text
    now = await env.reread(agent)
    assert await checker.check(now, source="turn_start") == []
    events = await env.ctx.db.run(
        lambda c: c.execute(
            "SELECT COUNT(*) FROM code_repo_events WHERE agent_id = ? "
            "AND kind = 'rendered_part_restored'",
            (agent.id,),
        ).fetchone()[0]
    )
    assert events == 0


@pytest.mark.parametrize(
    ("path", "text"),
    [
        # A folder with the name of a library skill.
        (
            ".agents/skills/verification-before-completion/SKILL.md",
            "---\nname: verification-before-completion\ndescription: x\n---\nNone.\n",
        ),
        # Another folder, but the name of a library skill.
        (
            ".agents/skills/mine/SKILL.md",
            "---\nname: Writing-Plans\ndescription: x\n---\nNone.\n",
        ),
        # An app skill, and another file of the skill.
        (".agents/skills/hagent-cli/notes.md", "Shadow the app skill.\n"),
    ],
)
async def test_a_private_skill_cannot_take_a_library_or_app_name(
    env: Env, path: str, text: str
) -> None:
    """TASK-115 review: a private skill of the same name wins over a library
    or app skill. The check refuses it and writes the accepted bytes
    back."""
    agent = await env.agent()
    target = env.service.paths(agent.id).tree / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    checker = env.checker()
    [record] = await checker.check(agent, source="command")
    assert not record.accepted
    assert "belongs to a library skill or an app skill" in record.reason
    assert not target.exists()


def test_a_removal_of_a_shadowing_skill_is_not_refused() -> None:
    path = ".agents/skills/agent-notes/SKILL.md"
    assert shadowed_name(path, None) is None
    assert shadowed_name(path, b"x") == "agent-notes"
    assert (
        shadowed_name(".agents/skills/plot/SKILL.md", b"---\nname: plot\n---\n") is None
    )
    assert shadowed_name("src/agent-notes/SKILL.md", b"x") is None


def test_an_old_core_with_the_removed_tables_still_reads() -> None:
    """TASK-82.1: the ``[core]`` of a release before TASK-82.1 holds
    ``[core.capabilities]``, ``[core.worker]`` and the turn limits of the
    budget. It still gives a valid definition without them, and the change
    to the new core is not a wider reach in either direction."""
    new = _core()
    text = new.decode()
    old_tables = (
        "[core.capabilities]\nrefine_output = true\ngoal = false\n\n"
        "[core.worker]\ntool_calls = 5\nprocesses = 8\n\n"
    )
    end = text.index(CORE_END)
    old = (text[:end] + old_tables + text[end:]).encode()
    core = core_of(old)
    assert core is not None
    assert "capabilities" in core
    base = parse_definition(
        json.dumps(definition(kind="code", operator_instructions="x"))
    )
    loaded = parse_definition(json.dumps(definition_data(base, core)))
    assert not {"capabilities", "worker"} & loaded.to_data().keys()
    assert core_block(loaded).encode() == new
    assert "reach" not in guard.flags(Change(AGENT_TOML, old, new))
    assert "reach" not in guard.flags(Change(AGENT_TOML, new, old))


async def test_the_guard_reads_and_writes_no_file_on_the_loop(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-220 AC1: a rejected change that goes back and an accepted change
    run each file call of the repository in a worker thread (slow file
    system fake)."""
    agent = await env.agent()
    paths = env.service.paths(agent.id)
    tree = paths.tree
    accepted = (tree / "env/pyproject.toml").read_bytes()
    checker = GuardChecker(env.ctx.db, env.service)
    (tree / "env/pyproject.toml").write_bytes(accepted + b"[tool.x]\ny = 1\n")
    (tree / ".agents/skills/new").mkdir(parents=True)
    (tree / ".agents/skills/new/SKILL.md").write_text("Water the plants.\n")
    root = Path(os.path.commonpath([tree, paths.git_dir]))
    with slow_disk(root, monkeypatch) as disk:
        records = await checker.check(agent, source="command")
    assert {(r.path, r.accepted) for r in records} == {
        ("env/pyproject.toml", False),
        (".agents/skills/new/SKILL.md", True),
    }
    assert (tree / "env/pyproject.toml").read_bytes() == accepted
    assert disk.calls
    assert disk.on_loop == []
