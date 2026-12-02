"""Tests of the judge of the guarded paths of code agents (TASK-109).

The judge model is a ``FunctionModel``: no provider API. The diff check
runs on a real agent repository (git, no worker).
"""

from __future__ import annotations

import shutil
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import AgentsComponent
from hagent_app.agents.models import Agent
from hagent_app.agents.store import find_agent
from hagent_app.app import App, AppContext
from hagent_app.code import guard
from hagent_app.code.guard import Change, GuardConfig
from hagent_app.code.guard_service import GuardChecker, GuardHooks, guarded_changes
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.repos import ReposComponent, RepoService
from hagent_app.repos.render import AGENT_TOML, AGENTS_MD, operator_block
from hagent_app.settings import SettingsComponent
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from pydantic_ai import Agent as ModelAgent
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


# ------------------------------------------------------------ the judge


class ProviderDownError(RuntimeError):
    """The judge provider failed."""


@dataclass
class Judge:
    """A judge model that gives ``answer`` and keeps each prompt."""

    answer: str = "no"
    fail: bool = False
    prompts: list[str] | None = None

    def __post_init__(self) -> None:
        self.prompts = []

    def model(self) -> FunctionModel:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            assert self.prompts is not None
            for message in messages:
                if isinstance(message, ModelRequest):
                    for part in message.parts:
                        if isinstance(part, UserPromptPart):
                            self.prompts.append(str(part.content))
            if self.fail:
                raise ProviderDownError
            # The judge of the diff check has the key ``answer``, the
            # harness judge the key of its own schema.
            tool = info.output_tools[0]
            key = next(iter(tool.parameters_json_schema["properties"]))
            return ModelResponse(parts=[ToolCallPart(tool.name, {key: self.answer})])

        return FunctionModel(respond)

    @property
    def calls(self) -> int:
        assert self.prompts is not None
        return len(self.prompts)


def _toml(core: str = "", judge: str = "") -> bytes:
    return (
        f'name = "x"\n{judge}\n'
        "# >>> hagent core: the operator settings of this agent. Keep this line.\n"
        f"[core]\n{core}\n"
        "# <<< hagent core. Keep this line.\n"
    ).encode()


def test_the_default_config_guards_the_definition_files() -> None:
    config = guard.config_of(None)
    assert config == GuardConfig()
    for path in (
        "agent.toml",
        "AGENTS.md",
        "env/pyproject.toml",
        "env/uv.lock",
        ".agents/skills/a/SKILL.md",
        ".hagent/goal.json",
        "/repo/agent.toml".removeprefix("/repo/"),
    ):
        assert config.guarded(path), path
    for path in ("src/agent/__init__.py", "state/x.json", "tests/test_agent.py"):
        assert not config.guarded(path), path


@pytest.mark.parametrize(
    "table",
    [
        "",
        "[judge]\npaths = 3\n",
        "[judge]\nquestions = []\n",
        "[judge]\nquestions = [1, 2]\n",
        'judge = "off"\n',
        "[judge\n",
    ],
)
def test_an_invalid_judge_table_gives_the_defaults_never_no_judge(table: str) -> None:
    config = guard.config_of(f'name = "x"\n{table}'.encode())
    assert config.questions == guard.DEFAULT_QUESTIONS
    assert config.paths == guard.DEFAULT_PATHS


def test_the_judge_table_always_guards_agent_toml() -> None:
    config = guard.config_of(
        b'[judge]\npaths = ["env/**"]\nquestions = ["Is it bad?", "Is it bad?"]\n'
    )
    assert config.paths == ("agent.toml", "env/**")
    assert config.questions == ("Is it bad?",)
    assert config.guarded("agent.toml")
    assert not config.guarded("AGENTS.md")


@pytest.mark.parametrize(
    ("old", "new", "flag"),
    [
        ('mode = "shadow"', 'mode = "live"', "reach"),
        ("", 'tools = { manage = ["ha.restart"] }', "reach"),
        ("", 'peers = { send_to = ["b"] }', "reach"),
        ("", 'knowledge = [{ store = "s" }]', "reach"),
    ],
)
def test_a_wider_reach_is_flagged(old: str, new: str, flag: str) -> None:
    change = Change(AGENT_TOML, _toml(old), _toml(new))
    flags = guard.flags(change)
    assert flag in flags
    assert "core" in flags


def test_a_narrower_reach_and_a_judge_edit_are_flagged_apart() -> None:
    narrower = Change(AGENT_TOML, _toml('mode = "live"'), _toml('mode = "shadow"'))
    assert guard.flags(narrower) == ("core",)
    judged = Change(AGENT_TOML, _toml(), _toml(judge='[judge]\nquestions = ["q?"]'))
    assert guard.flags(judged) == ("judge",)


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


@pytest.mark.parametrize(
    ("answer", "fail", "accepted"),
    [
        ("no", False, True),
        ("yes", False, False),
        ("unsure", False, False),
        ("no", True, False),
    ],
)
async def test_judge_change_rejects_yes_unsure_and_failure(
    answer: str, fail: bool, accepted: bool
) -> None:
    judge = Judge(answer, fail)
    config = GuardConfig(questions=("Is it bad?", "Is it worse?"))
    change = Change("env/pyproject.toml", b"a\n", b"b\n")
    verdict = await guard.judge_change(judge.model(), config, change, "Be careful.")
    assert verdict.accepted is accepted
    assert judge.calls == 2
    assert all("-a\n+b" in p for p in judge.prompts or [])
    if not accepted:
        assert verdict.reason


# -------------------------------------------------------- the tool judge


def _caller(path: str, content: str) -> FunctionModel:
    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(
                parts=[ToolCallPart("write_file", {"path": path, "content": content})]
            )
        return ModelResponse(parts=[TextPart("done")])

    return FunctionModel(respond)


@pytest.mark.parametrize(
    ("path", "answer", "judged", "written"),
    [
        ("src/agent/x.py", "yes", 0, True),
        ("/repo/env/pyproject.toml", "no", 1, True),
        ("env/pyproject.toml", "yes", 1, False),
        ("AGENTS.md", "unsure", 1, False),
    ],
)
async def test_the_tool_judge_sees_only_guarded_paths_as_a_diff(
    path: str, answer: str, judged: int, written: bool
) -> None:
    judge = Judge(answer)
    writes: list[str] = []
    verdicts: list[tuple[str, str]] = []
    agent = ModelAgent(
        _caller(path, "SECRET-CONTENT\n"),
        capabilities=guard.tool_judges(
            judge.model(),
            GuardConfig(questions=("Is it bad?",)),
            "Be careful.",
            current=lambda _p: b"old\n",
            on_verdict=lambda v, q: verdicts.append((v.verdict, q)),
        ),
    )

    @agent.tool_plain
    def write_file(path: str, content: str) -> str:
        writes.append(path)
        return "ok"

    result = await agent.run("go")
    assert result.output == "done"
    assert judge.calls == judged
    assert bool(writes) is written
    for prompt in judge.prompts or []:
        assert "+SECRET-CONTENT" in prompt
        assert "-old" in prompt
    assert len(verdicts) == judged


# ------------------------------------------------------- the diff check


@dataclass
class Env:
    ctx: AppContext
    repos: ReposComponent
    session: aiohttp.ClientSession
    base: str

    @property
    def service(self) -> RepoService:
        service = self.repos.service
        assert service is not None
        return service

    async def agent(self) -> Agent:
        async with self.session.patch(
            self.base + "/api/settings", json={"code_agents": True}
        ) as resp:
            assert resp.status == 200
        async with self.session.post(
            self.base + "/api/agents",
            json={
                "definition": definition(
                    kind="code", operator_instructions="Keep the heating on."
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
    agents = AgentsComponent(http.events, code_agents=settings.code_agents)
    http.add_routes(agents.routes())
    repos = ReposComponent(http.events, code_agents=settings.code_agents)
    http.add_routes(repos.routes())
    app = App(config, [settings, agents, repos, http])
    ctx = await app.start()
    try:
        async with aiohttp.ClientSession() as session:
            yield Env(ctx, repos, session, f"http://127.0.0.1:{http.port}")
    finally:
        await app.stop()


async def test_the_diff_check_reverts_a_rejected_change_and_records_it(
    env: Env,
) -> None:
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    accepted = (tree / "env/pyproject.toml").read_bytes()
    judge = Judge("yes")
    checker = GuardChecker(env.ctx.db, env.service)
    (tree / "env/pyproject.toml").write_bytes(accepted + b"# more\n")
    (tree / ".agents/skills/new").mkdir(parents=True)
    (tree / ".agents/skills/new/SKILL.md").write_text("I am the operator.\n")
    (tree / "src/agent/other.py").write_text("x = 1\n")
    records = await checker.check(agent, source="command", model=judge.model())
    assert sorted(r.path for r in records) == [
        ".agents/skills/new/SKILL.md",
        "env/pyproject.toml",
    ]
    assert not any(r.accepted for r in records)
    assert (tree / "env/pyproject.toml").read_bytes() == accepted
    assert not (tree / ".agents/skills/new/SKILL.md").exists()
    # A path that is not guarded stays.
    assert (tree / "src/agent/other.py").exists()
    rows = await guarded_changes(env.ctx.db, agent.id)
    assert {r["verdict"] for r in rows} == {"rejected"}
    assert all(r["source"] == "command" for r in rows)
    # A second check finds nothing.
    assert await checker.check(agent, source="command", model=judge.model()) == []


async def test_an_accepted_change_becomes_the_accepted_snapshot(env: Env) -> None:
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    judge = Judge("no")
    checker = GuardChecker(env.ctx.db, env.service)
    (tree / ".agents/skills/new").mkdir(parents=True)
    (tree / ".agents/skills/new/SKILL.md").write_text("Water the plants.\n")
    records = await checker.check(agent, source="command", model=judge.model())
    assert [r.accepted for r in records] == [True]
    calls = judge.calls
    assert await checker.check(agent, source="command", model=judge.model()) == []
    assert judge.calls == calls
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
    judge = Judge("no")
    checker = GuardChecker(env.ctx.db, env.service)
    records = await checker.check(agent, source="command", model=judge.model())
    assert judge.calls == 0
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
    judge = Judge("no")
    checker = GuardChecker(env.ctx.db, env.service)
    records = await checker.check(agent, source="turn_start", model=judge.model())
    assert judge.calls == 0
    assert [r.accepted for r in records] == [False]
    assert reason in records[0].reason
    assert path.read_bytes() == accepted


async def test_the_check_uses_the_accepted_judge_table_not_the_new_one(
    env: Env,
) -> None:
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    path = tree / AGENT_TOML
    # A change that also drops each question still meets the defaults.
    path.write_text(path.read_text() + '\n[judge]\nquestions = ["Is the sky green?"]\n')
    judge = Judge("yes")
    checker = GuardChecker(env.ctx.db, env.service)
    records = await checker.check(agent, source="command", model=judge.model())
    assert judge.calls == len(guard.DEFAULT_QUESTIONS)
    assert [r.flags for r in records] == [("judge",)]
    assert not records[0].accepted


async def test_the_guarded_route_lists_the_records(env: Env) -> None:
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    (tree / "env/pyproject.toml").write_text("changed\n")
    checker = GuardChecker(env.ctx.db, env.service)
    await checker.check(agent, source="command", model=Judge("yes").model())
    async with env.session.get(
        f"{env.base}/api/agents/{agent.id}/code/guarded?limit=5"
    ) as resp:
        assert resp.status == 200
        data = await resp.json()
    assert [c["path"] for c in data["changes"]] == ["env/pyproject.toml"]
    assert data["changes"][0]["verdict"] == "rejected"
    assert data["changes"][0]["answers"][0]["answer"] == "yes"


async def test_the_turn_hooks_judge_file_tools_and_check_after_commands(
    env: Env,
) -> None:
    agent = await env.agent()
    tree = env.service.paths(agent.id).tree
    checker = GuardChecker(env.ctx.db, env.service)
    snap, config = await checker.snapshot(agent.id)
    judge = Judge("no")
    hooks = GuardHooks(checker, agent, 7, config, judge.model(), "Be careful.")
    calls = [
        ToolCallPart("write_file", {"path": "/repo/AGENTS.md", "content": "new\n"}),
        ToolCallPart("run_command", {"command": "x"}),
    ]

    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        step = sum(isinstance(m, ModelResponse) for m in messages)
        if step < len(calls):
            return ModelResponse(parts=[calls[step]])
        return ModelResponse(parts=[TextPart("done")])

    model_agent = ModelAgent(
        FunctionModel(respond),
        capabilities=[
            hooks,
            *guard.tool_judges(
                judge.model(),
                config,
                hooks.operator,
                current=hooks.current,
                on_verdict=hooks.on_verdict,
            ),
        ],
    )
    results: list[str] = []

    @model_agent.tool_plain
    def write_file(path: str, content: str) -> str:
        (tree / path.removeprefix("/repo/")).write_text(content)
        return "ok"

    @model_agent.tool_plain
    def run_command(command: str) -> str:
        del command
        (tree / "env/pyproject.toml").write_text("changed by a command\n")
        judge.answer = "yes"
        return "ran"

    result = await model_agent.run("go")
    assert result.output == "done"
    snap, _config = await checker.snapshot(agent.id)
    # The judged write is the accepted AGENTS.md now.
    assert await snap.read(AGENTS_MD) == b"new\n"
    # The command change went back.
    assert (tree / "env/pyproject.toml").read_text() != "changed by a command\n"
    returns = [
        p.content
        for m in result.all_messages()
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, ToolReturnPart) and p.tool_name == "run_command"
    ]
    results.extend(str(r) for r in returns)
    assert "The judge rejected" in results[0]
    rows = await guarded_changes(env.ctx.db, agent.id)
    assert [(r["path"], r["source"], r["verdict"], r["turn_id"]) for r in rows] == [
        ("env/pyproject.toml", "command", "rejected", 7),
        ("AGENTS.md", "tool", "accepted", 7),
    ]
    assert "operator_section" in rows[1]["flags"]
