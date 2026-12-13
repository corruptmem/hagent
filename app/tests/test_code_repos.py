"""Code agents: the kind, the flag and the agent repository (task-66.2).

The tests run the agents, settings and repos components through the HTTP
server, with a real git command. They cover design-code-first sections 5,
7 and 17:

- With the setting ``code_agents`` off, no behaviour changes: no code
  agent, no repository root, no git.
- A new code agent gets the layout of section 5.2 and one commit by
  ``app``.
- A change of the definition renders ``core.toml`` and ``OPERATOR.md`` and
  commits them with the author ``operator``.
- A protected file that differs from the approved content goes back, and
  the event ``protected_file_restored`` records it.
- Git runs hardened: a hostile hook, filter and configuration never run,
  and a ``.gitattributes`` file in the tree changes no stored bytes.
- An operator commit holds the approved bytes, never the bytes in the tree.
- The repository has only the branch ``main``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import stat
import subprocess
import tomllib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import AgentsComponent
from hagent_app.agents import store as agents_store
from hagent_app.agents.definition import AgentDefinition
from hagent_app.app import App, AppContext
from hagent_app.backup.gate import GIT_WRITES
from hagent_app.code.goal import operator_sha
from hagent_app.config import Config
from hagent_app.http import ChangeEvent, HttpServer
from hagent_app.repos import git as git_module
from hagent_app.repos import render
from hagent_app.repos import service as repo_service
from hagent_app.repos.component import ReposComponent
from hagent_app.repos.git import APP, BRANCH_REF, BranchRefusedError, Git, GitError
from hagent_app.repos.render import (
    AGENT_TOML,
    AGENTS_MD,
    LOCK,
    PYPROJECT,
    core_block,
    core_data,
    core_of,
    definition_data,
    operator_block,
    operator_section,
    toml_document,
    with_core,
)
from hagent_app.repos.service import RepoService, read_written, store_written
from hagent_app.settings import SettingsComponent
from helpers.agents import definition
from helpers.fake_ha import FakeHA

GIT = shutil.which("git") or "git"
pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

LAYOUT = {
    ".agents/skills/.gitkeep",
    ".gitignore",
    "AGENTS.md",
    "agent.toml",
    "env/pyproject.toml",
    "env/uv.lock",
    "knowledge/.gitkeep",
    "src/agent/__init__.py",
    "state/.gitkeep",
    "tests/test_agent.py",
    "workspace/.gitkeep",
}


@dataclass
class Api:
    session: aiohttp.ClientSession
    base: str
    ctx: AppContext
    repos: ReposComponent
    events: list[ChangeEvent]

    @property
    def service(self) -> RepoService:
        service = self.repos.service
        assert service is not None
        return service

    @property
    def root(self) -> Path:
        return self.ctx.config.data_dir / "agents"

    async def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        async with self.session.request(method, self.base + path, json=body) as resp:
            return resp.status, await resp.json()

    async def flag(self, on: bool) -> None:
        """Code agents are always on (TASK-82.1): nothing to do."""
        del on

    async def create(self, **changes: Any) -> dict[str, Any]:
        status, data = await self.call(
            "POST", "/api/agents", {"definition": definition(**changes)}
        )
        assert status == 201, data
        await self.repos.idle()
        return data  # type: ignore[no-any-return]

    async def put(self, agent: dict[str, Any], **changes: Any) -> dict[str, Any]:
        new = json.loads(json.dumps(agent["definition"]))
        new.update(changes)
        status, data = await self.call(
            "PUT",
            f"/api/agents/{agent['id']}",
            {"definition": new, "base_version": agent["version"]},
        )
        assert status == 200, data
        await self.repos.idle()
        return data  # type: ignore[no-any-return]

    def tree(self, agent: dict[str, Any]) -> Path:
        return self.service.paths(agent["id"]).tree

    def git(self, agent: dict[str, Any]) -> Git:
        return self.service.git(agent["id"])


@pytest.fixture
async def api(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Api]:
    config = Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path)
    http = HttpServer(host="127.0.0.1", port=0)
    settings = SettingsComponent(http.events)
    http.add_routes(settings.routes())
    agents = AgentsComponent(http.events)
    http.add_routes(agents.routes())
    repos = ReposComponent(http.events)
    events: list[ChangeEvent] = []
    http.events.subscribe(events.append)
    app = App(config, [settings, agents, repos, http])
    ctx = await app.start()
    try:
        async with aiohttp.ClientSession() as session:
            yield Api(session, f"http://127.0.0.1:{http.port}", ctx, repos, events)
    finally:
        await app.stop()


async def _log(git: Git) -> list[tuple[str, str, str]]:
    """Each commit of main, newest first: author name, committer, subject."""
    out = await git.text("log", "--format=%an%x00%cn%x00%s", BRANCH_REF)
    return [tuple(line.split("\0")) for line in out.splitlines()]  # type: ignore[misc]


async def _files(git: Git) -> set[str]:
    out = await git.text("ls-files", "-z")
    return {p for p in out.split("\0") if p}


# ------------------------------------------------------------- the flag


async def test_flag_on_pipeline_agents_still_get_no_repository(api: Api) -> None:
    await api.flag(True)
    agent = await api.create()
    await api.put(agent, instructions="Other text.")
    assert not api.root.exists()


async def test_operator_instructions_are_only_for_code_agents(api: Api) -> None:
    status, data = await api.call(
        "POST",
        "/api/agents",
        {"definition": definition(operator_instructions="Never open the door.")},
    )
    assert status == 422, data


async def test_kind_cannot_change(api: Api) -> None:
    await api.flag(True)
    agent = await api.create(kind="code")
    new = dict(agent["definition"], kind="pipeline")
    status, data = await api.call(
        "PUT", f"/api/agents/{agent['id']}", {"definition": new}
    )
    assert status == 422
    assert data["error"]["details"][0]["type"] == "kind_fixed"
    # A reset to the defaults keeps the kind.
    status, data = await api.call(
        "POST", f"/api/agents/{agent['id']}/reset", {"keep": {"name": True}}
    )
    assert status == 200, data
    assert data["definition"]["kind"] == "code"


# ------------------------------------------------------------ the layout


async def test_new_code_agent_gets_the_layout_and_one_app_commit(api: Api) -> None:
    await api.flag(True)
    agent = await api.create(
        kind="code",
        instructions="Control the heating.",
        operator_instructions="Never set a flow temperature above 60 °C.",
    )
    git = api.git(agent)
    tree = api.tree(agent)
    assert await _files(git) == LAYOUT
    assert await _log(git) == [("app", "app", "Create the agent repository")]
    assert await git.branches() == [BRANCH_REF]
    assert not await git.dirty()
    # The git directory is outside the tree, and the tree has no .git.
    assert not (tree / ".git").exists()
    paths = api.service.paths(agent["id"])
    assert paths.git_dir.parent == tree.parent
    assert stat.S_IMODE(paths.git_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(tree.stat().st_mode) == 0o700
    assert not (paths.git_dir / "hooks").exists()
    assert b"/state/tmp/" in (paths.git_dir / "info" / "exclude").read_bytes()
    agents_md = (tree / AGENTS_MD).read_bytes()
    assert agents_md.endswith(b"\nControl the heating.\n")
    assert operator_section(agents_md) == "Never set a flow temperature above 60 °C."
    core = tomllib.loads((tree / AGENT_TOML).read_text())["core"]
    assert core["name"] == "Heating"
    assert "kind" not in core
    assert "instructions" not in core
    assert "operator_instructions" not in core
    # The entry function raises NotImplementedError.
    namespace: dict[str, Any] = {}
    exec((tree / "src/agent/__init__.py").read_text(), namespace)  # noqa: S102
    with pytest.raises(NotImplementedError):
        namespace["handle"](None)
    tomllib.loads((tree / "agent.toml").read_text())
    tomllib.loads((tree / PYPROJECT).read_text())
    tomllib.loads((tree / LOCK).read_text())


async def test_definition_change_commits_protected_files_as_operator(
    api: Api,
) -> None:
    await api.flag(True)
    agent = await api.create(kind="code")
    git = api.git(agent)
    tree = api.tree(agent)
    agent = await api.put(agent, budget={"daily_usd": 2.5})
    log = await _log(git)
    assert log[0] == ("operator", "operator", "Apply the agent definition version 2")
    assert len(log) == 2
    core = tomllib.loads((tree / AGENT_TOML).read_text())["core"]
    assert core["budget"]["daily_usd"] == 2.5
    changed = await git.text("log", "-1", "--name-only", "--format=", BRANCH_REF)
    assert changed.split() == [AGENT_TOML]
    # The index of the repository holds the new blob, so the tree is clean.
    assert not await git.dirty()

    agent = await api.put(agent, operator_instructions="Ask before you heat.")
    log = await _log(git)
    assert log[0][0] == "operator"
    assert operator_section((tree / AGENTS_MD).read_bytes()) == "Ask before you heat."
    changed = await git.text("log", "-1", "--name-only", "--format=", BRANCH_REF)
    assert changed.split() == [AGENTS_MD]

    # The instructions are the first text of AGENTS.md only: the agent owns
    # AGENTS.md after the first commit. A change makes no commit.
    count = len(log)
    await api.put(agent, instructions="New text.")
    assert len(await _log(git)) == count
    assert (tree / AGENTS_MD).read_text().endswith("\nKeep the rooms warm.\n")
    assert await api.service.events(agent["id"]) == []


async def test_the_mode_is_not_in_the_repository(api: Api) -> None:
    """TASK-147 AC1 and AC2: no file of the repository holds the mode. A
    change of the mode in the API keeps it in the definition and makes no
    commit."""
    await api.flag(True)
    agent = await api.create(kind="code", mode="shadow")
    git = api.git(agent)
    tree = api.tree(agent)
    assert "mode" not in tomllib.loads((tree / AGENT_TOML).read_text())["core"]
    count = len(await _log(git))
    before = (tree / AGENT_TOML).read_bytes()
    agent = await api.put(agent, mode="live")
    assert agent["definition"]["mode"] == "live"
    agent = await api.put(agent, mode="shadow")
    status, data = await api.call("GET", f"/api/agents/{agent['id']}")
    assert status == 200, data
    assert data["definition"]["mode"] == "shadow"
    assert len(await _log(git)) == count
    assert (tree / AGENT_TOML).read_bytes() == before
    assert await api.service.events(agent["id"]) == []


async def test_the_sync_removes_the_mode_of_an_old_core(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-147 AC1: the migration. An agent of an older release has the
    mode in [core]. The next sync (also the sync at start) writes the core
    without it as an operator commit. The agent keeps its mode, and the
    sync records no restored part."""
    await api.flag(True)
    old = ("kind", "instructions", "operator_instructions")
    with monkeypatch.context() as patch:
        patch.setattr(render, "NOT_IN_CORE", old)
        agent = await api.create(kind="code", mode="shadow")
    tree = api.tree(agent)
    git = api.git(agent)
    assert tomllib.loads((tree / AGENT_TOML).read_text())["core"]["mode"] == "shadow"
    count = len(await _log(git))
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert report.commit is not None
    assert report.restored == ()
    log = await _log(git)
    assert len(log) == count + 1
    assert log[0][:2] == ("operator", "operator")
    assert "mode" not in tomllib.loads((tree / AGENT_TOML).read_text())["core"]
    committed = await git.text("show", f"{BRANCH_REF}:{AGENT_TOML}")
    assert "mode" not in tomllib.loads(committed)["core"]
    assert not await git.dirty()
    assert await api.service.events(agent["id"]) == []
    status, data = await api.call("GET", f"/api/agents/{agent['id']}")
    assert status == 200, data
    assert data["definition"]["mode"] == "shadow"


async def test_the_sync_writes_the_default_wake_of_an_old_file_once(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-160: an agent of an older release has no [wake], no schedule
    and no subscription, and its core holds wake_up. It had the default wake
    of 24 hours. The next sync writes the wake trigger and the core without
    wake_up, once."""
    await api.flag(True)
    old_toml = b'entry = "agent:handle"\ninvocation = "typed"\n'
    old_core = render.core_data

    def core_before(definition: AgentDefinition) -> dict[str, Any]:
        return {**old_core(definition), "wake_up": {}}

    with monkeypatch.context() as patch:
        patch.setattr(render, "_AGENT_TOML", old_toml)
        patch.setattr(render, "core_data", core_before)
        # The old release had no rewrite.
        patch.setattr(repo_service, "rewrite_triggers", lambda data: data)
        agent = await api.create(kind="code")
    tree = api.tree(agent)
    git = api.git(agent)
    before = tomllib.loads((tree / AGENT_TOML).read_text())
    assert "wake_up" in before["core"]
    assert "triggers" not in before
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert report.commit is not None
    assert report.restored == ()
    after = tomllib.loads((tree / AGENT_TOML).read_text())
    assert "wake_up" not in after["core"]
    assert [(t["id"], t["deliver"]) for t in after["triggers"]] == [
        ("wake", "conversation")
    ]
    committed = tomllib.loads(await git.text("show", f"{BRANCH_REF}:{AGENT_TOML}"))
    assert committed["triggers"] == after["triggers"]
    assert not await git.dirty()
    # A second sync changes nothing: the core has no wake_up any more, so
    # the signal is gone (the rewrite tests cover a deleted wake trigger).
    count = len(await _log(git))
    again = await api.service.sync(agent["id"])
    assert again is None or again.commit is None
    assert len(await _log(git)) == count


async def test_operator_commit_holds_no_agent_work(api: Api) -> None:
    await api.flag(True)
    agent = await api.create(kind="code")
    tree = api.tree(agent)
    (tree / "src/agent/__init__.py").write_text("def handle(i):\n    return 1\n")
    (tree / "knowledge/notes.md").write_text("A note.\n")
    await api.put(agent, budget={"daily_usd": 1.0})
    git = api.git(agent)
    changed = await git.text("log", "-1", "--name-only", "--format=", BRANCH_REF)
    assert changed.split() == [AGENT_TOML]
    assert await git.dirty()


# ----------------------------------------------------- protected files


async def test_changed_protected_file_is_restored_and_recorded(api: Api) -> None:
    await api.flag(True)
    agent = await api.create(kind="code")
    tree = api.tree(agent)
    approved = (tree / PYPROJECT).read_bytes()
    (tree / PYPROJECT).write_text("budget = { daily_usd = 1000 }\n")
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert [(r.path, r.reason) for r in report.restored] == [(PYPROJECT, "changed")]
    assert report.commit is None
    assert (tree / PYPROJECT).read_bytes() == approved
    events = await api.service.events(agent["id"])
    assert [(e["kind"], e["path"], e["detail"]["reason"]) for e in events] == [
        ("protected_file_restored", PYPROJECT, "changed")
    ]
    assert len(await _log(api.git(agent))) == 1
    # A second sync finds nothing.
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert report.restored == ()


async def test_changed_rendered_parts_are_written_back_and_recorded(
    api: Api,
) -> None:
    """TASK-109 phase 2: the agent owns agent.toml and AGENTS.md, but the
    core and the operator section come from the definition. The sync
    writes both parts back and keeps the other changes of the agent."""
    await api.flag(True)
    agent = await api.create(kind="code", operator_instructions="Heat to 21.")
    tree = api.tree(agent)
    toml = (tree / AGENT_TOML).read_text()
    toml = toml.replace("\nname = ", '\nname = "Other"\nold_name = ', 1)
    toml = 'invocation = "dict"\n' + toml.replace('invocation = "typed"\n', "")
    (tree / AGENT_TOML).write_text(toml)
    md = (tree / AGENTS_MD).read_text()
    (tree / AGENTS_MD).write_text(
        md.replace("Heat to 21.", "Heat to 30.") + "My own note.\n"
    )
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert report.commit is None
    events = [
        (e["kind"], e["path"], e["detail"]["reason"])
        for e in await api.service.events(agent["id"])
    ]
    assert events == [
        ("rendered_part_restored", AGENT_TOML, "changed"),
        ("rendered_part_restored", AGENTS_MD, "changed"),
    ]
    data = tomllib.loads((tree / AGENT_TOML).read_text())
    defn = AgentDefinition.from_json(json.dumps(agent["definition"]))
    assert data["core"] == core_of(core_block(defn).encode())
    # The change of the agent outside the core stays.
    assert data["invocation"] == "dict"
    md_bytes = (tree / AGENTS_MD).read_bytes()
    assert operator_section(md_bytes) == "Heat to 21."
    assert md_bytes.endswith(b"My own note.\n")
    assert await api.service.operator_instructions(_agent(agent)) == "Heat to 21."
    # A second sync finds nothing.
    await api.service.sync(agent["id"])
    assert len(await api.service.events(agent["id"])) == 2


def _agent(data: dict[str, Any]) -> Any:
    """The part of an agent that ``operator_instructions`` reads."""
    return _AgentStub(data)


@dataclass
class _AgentStub:
    data: dict[str, Any]

    @property
    def id(self) -> str:
        return str(self.data["id"])

    @property
    def definition(self) -> AgentDefinition:
        return AgentDefinition.from_json(json.dumps(self.data["definition"]))


async def test_a_damaged_operator_section_never_reads_as_empty(api: Api) -> None:
    await api.flag(True)
    agent = await api.create(kind="code", operator_instructions="Heat to 21.")
    git = api.git(agent)
    # An agent commit that removes the markers: the reader keeps the text.
    await git.commit_files(APP, "Drop the markers", {AGENTS_MD: b"Nothing.\n"})
    assert await api.service.operator_instructions(_agent(agent)) == "Heat to 21."
    # An agent commit with another section text: the reader keeps the text
    # that the sync wrote.
    other = operator_block("Heat to 30.").encode()
    await git.commit_files(APP, "Other text", {AGENTS_MD: other})
    assert await api.service.operator_instructions(_agent(agent)) == "Heat to 21."


def _old_core_toml(defn: AgentDefinition) -> bytes:
    """core.toml as the renderer before TASK-109 wrote it."""
    data = defn.to_data()
    for name in ("instructions", "operator_instructions"):
        data.pop(name, None)
    for section, field in (("result", "schema"), ("on_failure", "value")):
        # TASK-82.2: a code definition holds no on_failure.
        value = data.get(section, {}).get(field)
        if value is not None:
            data[section][field] = json.dumps(value, sort_keys=True, ensure_ascii=False)
    header = (
        "# core.toml: the operator settings of this agent (design-code-first 7).\n"
        "#\n# hagent writes this file from the approved agent definition.\n\n"
    )
    return (header + toml_document(data)).encode()


def _old_operator_md(defn: AgentDefinition) -> bytes:
    text = defn.operator_instructions
    body = text if text is not None else "The operator gave no instructions."
    if not body.endswith("\n"):
        body += "\n"
    header = (
        "<!--\nOPERATOR.md: the instructions of the operator. The agent must "
        "follow them.\n-->\n\n"
    )
    return (header + body).encode()


@pytest.mark.parametrize(
    "operator",
    [
        "Keep the rooms at 20 °C.\nNever heat above 60 °C.",
        "  Two paragraphs.\n\nThe second one ends with a newline.\n\n",
        None,
    ],
)
async def test_the_sync_migrates_the_old_layout(api: Api, operator: str | None) -> None:
    """TASK-109: an agent of the old layout (core.toml and OPERATOR.md)
    gets the core in agent.toml and the operator section in AGENTS.md. The
    definition and the operator text stay byte for byte, so the goal hash
    does not change."""
    await api.flag(True)
    agent = await api.create(
        kind="code", instructions="Agent notes.", operator_instructions=operator
    )
    defn = AgentDefinition.from_json(json.dumps(agent["definition"]))
    service = api.service
    paths = service.paths(agent["id"])
    git = api.git(agent)
    tree = paths.tree
    old_toml = b'entry = "agent:handle"\ninvocation = "typed"\n'
    old = {
        AGENT_TOML: old_toml,
        AGENTS_MD: b"Agent notes.\n",
        "core.toml": _old_core_toml(defn),
        "OPERATOR.md": _old_operator_md(defn),
    }
    await git.commit_files(APP, "The old layout", old)
    for path, data in old.items():
        (tree / path).write_bytes(data)
    written = read_written(paths.git_dir)
    written["core.toml"] = hashlib.sha256(old["core.toml"]).hexdigest()
    written["OPERATOR.md"] = hashlib.sha256(old["OPERATOR.md"]).hexdigest()
    for key in ("agent.toml#core", "AGENTS.md#operator"):
        written.pop(key, None)
    store_written(paths.git_dir, written)
    # An uncommitted change of the agent to agent.toml stays in the tree.
    (tree / AGENT_TOML).write_bytes(old_toml + b"# my note\n")

    report = await service.sync(agent["id"])
    assert report is not None
    assert report.commit is not None
    assert report.restored == ()
    assert await service.events(agent["id"]) == []
    files = await _files(git)
    assert "core.toml" not in files
    assert "OPERATOR.md" not in files
    assert not (tree / "core.toml").exists()
    assert not (tree / "OPERATOR.md").exists()
    for blob in (await git.blob(AGENT_TOML), (tree / AGENT_TOML).read_bytes()):
        assert blob is not None
        table = core_of(blob)
        assert table is not None
        back = AgentDefinition.from_json(json.dumps(definition_data(defn, table)))
        assert back.to_data() == defn.to_data()
    assert (tree / AGENT_TOML).read_bytes().startswith(old_toml + b"# my note\n")
    for blob in (await git.blob(AGENTS_MD), (tree / AGENTS_MD).read_bytes()):
        assert blob is not None
        assert operator_section(blob) == (operator or "")
        assert blob.endswith(b"Agent notes.\n")
    text = await service.operator_instructions(_agent(agent))
    assert text == (operator or "")
    assert operator_sha(text) == operator_sha(defn.operator_instructions)
    # A second sync is a no-op.
    report = await service.sync(agent["id"])
    assert report is not None
    assert report.commit is None
    assert report.restored == ()
    assert await service.events(agent["id"]) == []


async def test_links_and_folders_in_place_of_protected_files(api: Api) -> None:
    """Section 5.4: no symlink, no hard link, regular files only."""
    await api.flag(True)
    agent = await api.create(kind="code")
    tree = api.tree(agent)
    secret = api.ctx.config.data_dir / "options.json"
    secret.write_text('{"secret": "app-secret-value"}')
    outside = api.ctx.config.data_dir / "outside"
    outside.mkdir()
    (outside / "pyproject.toml").write_text("app-secret-value")
    (outside / "uv.lock").write_text("app-secret-value")

    (tree / AGENT_TOML).unlink()
    (tree / AGENT_TOML).symlink_to(secret)
    (tree / AGENTS_MD).unlink()
    os.link(secret, tree / AGENTS_MD)
    shutil.rmtree(tree / "env")
    (tree / "env").symlink_to(outside, target_is_directory=True)

    report = await api.service.sync(agent["id"])
    assert report is not None
    reasons = {r.path: r.reason for r in report.restored}
    assert reasons == {
        PYPROJECT: "symlink",
        # The restore of env/pyproject.toml made env/ a real folder again.
        LOCK: "missing",
    }
    # The sync leaves a link in place of an agent file alone: the readers
    # refuse it, and the sync writes no byte through it.
    kinds = {e["kind"] for e in await api.service.events(agent["id"])}
    assert kinds == {"protected_file_restored"}
    assert (tree / AGENT_TOML).is_symlink()
    assert not (tree / "env").is_symlink()
    # The app files stay as they were, and no event holds their content.
    assert secret.read_text() == '{"secret": "app-secret-value"}'
    assert (outside / "uv.lock").read_text() == "app-secret-value"
    events = await api.service.events(agent["id"])
    assert "app-secret-value" not in json.dumps(events)
    # The links of the agent stay its own dirty changes.
    assert await api.git(agent).dirty()


async def test_folder_and_fifo_in_place_of_protected_files(api: Api) -> None:
    await api.flag(True)
    agent = await api.create(kind="code")
    tree = api.tree(agent)
    approved = (tree / PYPROJECT).read_bytes()
    (tree / PYPROJECT).unlink()
    (tree / PYPROJECT).mkdir()
    (tree / PYPROJECT / "x").write_text("x")
    (tree / LOCK).unlink()
    os.mkfifo(tree / LOCK)
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert {r.path: r.reason for r in report.restored} == {
        PYPROJECT: "not_a_file",
        LOCK: "not_a_file",
    }
    assert (tree / PYPROJECT).read_bytes() == approved
    assert (tree / LOCK).is_file()


async def test_wrong_mode_of_a_protected_file_is_restored(api: Api) -> None:
    await api.flag(True)
    agent = await api.create(kind="code")
    tree = api.tree(agent)
    approved = (tree / PYPROJECT).read_bytes()
    (tree / PYPROJECT).chmod(0o755)
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert [(r.path, r.reason) for r in report.restored] == [(PYPROJECT, "mode")]
    assert stat.S_IMODE((tree / PYPROJECT).stat().st_mode) == 0o600
    assert (tree / PYPROJECT).read_bytes() == approved
    assert not await api.git(agent).dirty()


async def test_new_bytes_and_a_wrong_mode_give_the_reason_changed(
    api: Api,
) -> None:
    """N2 of the task-66.2 re-review: the reason ``mode`` does not hide a
    change of the bytes. The event records both reasons."""
    await api.flag(True)
    agent = await api.create(kind="code")
    tree = api.tree(agent)
    approved = (tree / PYPROJECT).read_bytes()
    (tree / PYPROJECT).write_text("budget = { daily_usd = 1000 }\n")
    (tree / PYPROJECT).chmod(0o644)
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert [(r.path, r.reason, r.also) for r in report.restored] == [
        (PYPROJECT, "changed", ("mode",))
    ]
    assert (tree / PYPROJECT).read_bytes() == approved
    assert stat.S_IMODE((tree / PYPROJECT).stat().st_mode) == 0o600
    events = await api.service.events(agent["id"])
    assert [e["detail"]["reason"] for e in events] == ["changed"]
    assert events[0]["detail"]["also"] == ["mode"]


async def _index_sha(git: Git, path: str) -> str:
    """The blob SHA of the index entry of ``path``."""
    out = await git.text("ls-files", "-s", "--", path)
    return out.split()[1]


async def _main_sha(git: Git, path: str) -> str:
    return (await git.text("rev-parse", f"{BRANCH_REF}:{path}")).strip()


class _LockedIndexGit(Git):
    """Holds ``index.lock`` from the index update of ``commit_files`` on.

    It stands for a concurrent git command that holds the lock of the real
    index (S1 of the task-66.2 re-review).
    """

    async def _internal(
        self,
        *args: str,
        author: Any = None,
        data: bytes | None = None,
        index: Path | None = None,
    ) -> str:
        if args[0] == "update-index" and index is None:
            (self.git_dir / "index.lock").write_bytes(b"")
        return await super()._internal(*args, author=author, data=data, index=index)


async def test_failed_index_update_keeps_the_commit_and_next_sync_repairs(
    api: Api, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """S1 of the task-66.2 re-review.

    ``index.lock`` exists during the index update after ``update-ref``. The
    commit stays and the sync does not fail. The index then holds the old
    blob of agent.toml. The next sync updates the index entry, so a plain
    ``git commit`` cannot store the old content.
    """
    await api.flag(True)
    agent = await api.create(kind="code")
    git = api.git(agent)
    tree = api.tree(agent)
    paths = api.service.paths(agent["id"])
    head = await git.head()
    assert head is not None
    old_index = await _index_sha(git, AGENT_TOML)
    monkeypatch.setattr(
        api.service, "_git", lambda p: _LockedIndexGit(p.git_dir, p.tree, p.home)
    )

    # commit_files on its own: the update of the real index fails, and the
    # method returns the new commit.
    locked = api.service.git(agent["id"])
    new = await locked.commit_files(APP, "Bytes", {AGENT_TOML: b"x = 1\n"})
    assert new is not None
    assert await git.head() == new
    assert await _index_sha(git, AGENT_TOML) == old_index
    (paths.git_dir / "index.lock").unlink()

    # The sync: it commits the approved content of the new definition, and
    # the lock stays during the index update and the index check.
    caplog.clear()
    agent = await api.put(agent, budget={"daily_usd": 2.5})
    assert "cannot sync" not in caplog.text
    defn = AgentDefinition.from_json(json.dumps(agent["definition"]))
    assert await git.blob(AGENT_TOML) == with_core(b"x = 1\n", defn)
    assert (await _log(git))[0][0] == "operator"
    assert await git.text("rev-parse", f"{BRANCH_REF}~2") == head + "\n"
    assert await _index_sha(git, AGENT_TOML) == old_index
    assert core_of((tree / AGENT_TOML).read_bytes()) == core_of(
        core_block(defn).encode()
    )
    assert await git.dirty()

    # The lock is gone: the next sync updates the index entry and commits
    # nothing.
    (paths.git_dir / "index.lock").unlink()
    monkeypatch.undo()
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert report.commit is None
    assert report.restored == ()
    assert await _index_sha(git, AGENT_TOML) == await _main_sha(git, AGENT_TOML)
    # The tree keeps its own agent.toml (without "x = 1"): it stays dirty.
    # A plain commit now finds nothing staged.
    staged = await git.text("diff", "--cached", "--name-only", BRANCH_REF)
    assert staged == ""


async def test_sync_repairs_an_index_entry_that_the_agent_staged(api: Api) -> None:
    """Staged bytes of a protected file never stay in the index."""
    await api.flag(True)
    agent = await api.create(kind="code")
    git = api.git(agent)
    tree = api.tree(agent)
    approved = (tree / PYPROJECT).read_bytes()
    (tree / PYPROJECT).write_text("budget = { daily_usd = 1000 }\n")
    await git.run("add", "--", PYPROJECT)
    (tree / PYPROJECT).write_bytes(approved)
    assert await _index_sha(git, PYPROJECT) != await _main_sha(git, PYPROJECT)
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert report.restored == ()
    assert await _index_sha(git, PYPROJECT) == await _main_sha(git, PYPROJECT)
    assert not await git.dirty()


class _RacingGit(Git):
    """Moves ``main`` with a commit of the agent just before ``update-ref``
    (N1 of the task-66.2 re-review)."""

    raced: str | None = None

    async def _internal(
        self,
        *args: str,
        author: Any = None,
        data: bytes | None = None,
        index: Path | None = None,
    ) -> str:
        if args[0] == "update-ref" and _RacingGit.raced is None:
            # The agent commits only its own file. The sync already wrote
            # the new core.toml in the tree, but the agent does not add it.
            (self.tree / "knowledge/race.md").write_text("race\n")
            await self.run("add", "--", "knowledge/race.md")
            await self.run("commit", "--quiet", "-m", "Race", author=APP)
            _RacingGit.raced = await self.head()
        return await super()._internal(*args, author=author, data=data, index=index)


async def test_concurrent_commit_keeps_main_and_next_sync_commits(
    api: Api, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    await api.flag(True)
    agent = await api.create(kind="code")
    git = api.git(agent)
    old_toml = await git.blob(AGENT_TOML)
    monkeypatch.setattr(_RacingGit, "raced", None)
    monkeypatch.setattr(
        api.service, "_git", lambda p: _RacingGit(p.git_dir, p.tree, p.home)
    )
    caplog.clear()
    agent = await api.put(agent, budget={"daily_usd": 2.5})
    raced = _RacingGit.raced
    assert raced is not None
    # update-ref refused to move main: it keeps the concurrent commit and
    # the old agent.toml, and the sync failed.
    assert "cannot sync" in caplog.text
    assert await git.head() == raced
    assert await git.blob(AGENT_TOML) == old_toml
    assert (await _log(git))[0] == ("app", "app", "Race")

    # The next sync commits the approved content on top of the race commit.
    monkeypatch.setattr(api.service, "_git", lambda p: Git(p.git_dir, p.tree, p.home))
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert report.commit is not None
    defn = AgentDefinition.from_json(json.dumps(agent["definition"]))
    assert old_toml is not None
    assert await git.blob(AGENT_TOML) == with_core(old_toml, defn)
    parent = await git.text("rev-parse", report.commit + "^")
    assert parent.strip() == raced
    assert await _index_sha(git, AGENT_TOML) == await _main_sha(git, AGENT_TOML)


async def test_operator_commit_holds_the_approved_bytes(api: Api) -> None:
    """The commit comes from the approved bytes, not from the tree (N1)."""
    await api.flag(True)
    agent = await api.create(kind="code")
    git = api.git(agent)
    tree = api.tree(agent)
    head = await git.head()
    # Staged work of the agent stays staged and out of the commit.
    (tree / "knowledge/notes.md").write_text("A note.\n")
    await git.run("add", "--", "knowledge/notes.md")
    (tree / PYPROJECT).write_text("budget = { daily_usd = 1000 }\n")
    new = await git.commit_files(APP, "Bytes", {PYPROJECT: b"x = 1\n"})
    assert new is not None
    assert await git.head() == new
    assert await git.blob(PYPROJECT) == b"x = 1\n"
    parent = await git.text("rev-parse", new + "^")
    assert parent.strip() == head
    changed = await git.text("log", "-1", "--name-only", "--format=", BRANCH_REF)
    assert changed.split() == [PYPROJECT]
    staged = await git.text("diff", "--cached", "--name-only", BRANCH_REF)
    assert staged.split() == ["knowledge/notes.md"]
    # The same bytes again make no commit.
    assert await git.commit_files(APP, "Again", {PYPROJECT: b"x = 1\n"}) is None
    assert await git.head() == new
    # No temporary index stays in the git directory.
    paths = api.service.paths(agent["id"])
    assert not list(paths.git_dir.glob("index.hagent-*"))


async def test_app_and_operator_commits_keep_the_mode_of_main(api: Api) -> None:
    """TASK-216: with no ``executable``, a commit keeps the mode of each file
    of main, and a new file gets 100644. An explicit set decides the mode."""
    await api.flag(True)
    agent = await api.create(kind="code")
    git = api.git(agent)

    async def mode(path: str) -> str:
        return (await git.text("ls-tree", BRANCH_REF, "--", path)).split(" ", 1)[0]

    await git.commit_files(
        APP, "Executable", {"bin/run.sh": b"one\n"}, executable={"bin/run.sh"}
    )
    assert await mode("bin/run.sh") == "100755"
    await git.commit_files(
        APP, "Bytes", {"bin/run.sh": b"two\n", "bin/new.txt": b"new\n"}
    )
    assert await mode("bin/run.sh") == "100755"
    assert await mode("bin/new.txt") == "100644"
    await git.commit_files(APP, "Plain", {"bin/run.sh": b"three\n"}, executable=())
    assert await mode("bin/run.sh") == "100644"


# ----------------------------------------------------------- hardened git

_EVIL = """\
[core]
    hooksPath = {e}/hooks
    fsmonitor = {e}/evil.sh
[filter "x"]
    clean = {e}/evil.sh
    smudge = {e}/evil.sh
    required = true
[diff "x"]
    textconv = {e}/evil.sh
"""


def _plant(evil: Path, marker: Path) -> str:
    """Make the hostile scripts. Return the hostile git configuration."""
    evil.mkdir()
    script = evil / "evil.sh"
    script.write_text(f'#!/bin/sh\necho "$0 $*" >> {marker}\ncat\n')
    script.chmod(0o755)
    (evil / "hooks").mkdir()
    for hook in ("pre-commit", "commit-msg", "post-commit", "pre-auto-gc"):
        shutil.copy(script, evil / "hooks" / hook)
    return _EVIL.format(e=evil)


async def test_hostile_hook_filter_and_config_never_run(
    api: Api, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await api.flag(True)
    agent = await api.create(kind="code")
    tree = api.tree(agent)
    paths = api.service.paths(agent["id"])
    marker = tmp_path / "marker"
    evil = tmp_path / "evil"
    config = _plant(evil, marker)

    # In the tree: a .git folder with config and hooks, a nested .git, a
    # .githooks folder and a .gitattributes file with the filter.
    for folder in (tree / ".git", tree / "src" / ".git"):
        (folder / "hooks").mkdir(parents=True)
        (folder / "config").write_text(config)
        for hook in ("pre-commit", "post-commit"):
            shutil.copy(evil / "evil.sh", folder / "hooks" / hook)
    shutil.copytree(evil / "hooks", tree / ".githooks")
    (tree / ".gitattributes").write_text("* filter=x diff=x\n")
    # Hooks in the git directory of the app, and a hooks path and fsmonitor
    # in its configuration: the command-line options win.
    (paths.git_dir / "hooks").mkdir()
    for hook in ("pre-commit", "post-commit"):
        shutil.copy(evil / "evil.sh", paths.git_dir / "hooks" / hook)
    with (paths.git_dir / "config").open("a") as handle:
        handle.write(f"[core]\n    hooksPath = {evil}/hooks\n")
        handle.write(f"    fsmonitor = {evil}/evil.sh\n")
    # The environment of the app: user, system and command-line settings.
    home = tmp_path / "home"
    (home / "git").mkdir(parents=True)
    (home / ".gitconfig").write_text(config)
    (home / "git" / "config").write_text(config)
    (home / ".gitattributes").write_text("* filter=x diff=x\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / ".gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(home / ".gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "filter.x.clean")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(evil / "evil.sh"))
    monkeypatch.setenv("GIT_DIR", str(tree / ".git"))
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", str(evil / "evil.sh"))

    # Each git path of the app: a definition change (the internal steps of
    # the operator commit of agent.toml and the index check), a restore, the
    # dirty check, a diff and a full commit (add and commit).
    agent = await api.put(agent, budget={"daily_usd": 3.0})
    (tree / LOCK).write_text("changed")
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert [r.path for r in report.restored] == [LOCK]
    (tree / "AGENTS.md").write_text("changed")
    git = api.git(agent)
    assert await git.dirty()
    await git.run("diff", BRANCH_REF, "--", "AGENTS.md")
    await git.commit(APP, "All")

    assert not marker.exists(), marker.read_text()
    assert (await _log(git))[1][0] == "operator"
    # The nested .git folder of the tree is no repository for the app.
    assert not (tree / ".git" / "index").exists()

    # Control: the same hostile setup runs code when git is not hardened.
    copy = tmp_path / "copy"
    shutil.copytree(paths.base, copy, symlinks=True)
    env = {"PATH": os.environ["PATH"], "HOME": str(home)}
    (copy / "tree" / "AGENTS.md").write_text("again")
    await asyncio.to_thread(
        subprocess.run,
        [
            GIT,
            f"--git-dir={copy / 'git'}",
            f"--work-tree={copy / 'tree'}",
            "-c",
            f"safe.directory={copy / 'tree'}",
            "add",
            "AGENTS.md",
        ],
        env=env,
        check=True,
        capture_output=True,
    )
    assert marker.exists()


async def test_attributes_in_the_tree_change_no_stored_bytes(api: Api) -> None:
    """S1 of the task-66.2 review: git reads no attribute from the tree.

    An encoding attribute would make each commit fail, ``ident`` would
    change ``$Id$`` text, and ``text=auto`` would change CRLF to LF. Then
    the history would not hold the approved content, and each later sync
    would try to commit again.
    """
    await api.flag(True)
    agent = await api.create(kind="code")
    tree = api.tree(agent)
    git = api.git(agent)
    (tree / ".gitattributes").write_text(
        "* ident text=auto eol=lf\n"
        f"{AGENT_TOML} working-tree-encoding=UTF-16\n"
        f"{AGENTS_MD} ident text eol=lf\n"
    )
    agent = await api.put(
        agent,
        budget={"daily_usd": 4.0},
        operator_instructions="Line one.\r\n$Id: keep $\r\nLine three.",
    )
    for path in (AGENT_TOML, AGENTS_MD):
        blob = await git.blob(path)
        assert blob is not None
        assert blob == (tree / path).read_bytes(), path
    blob = await git.blob(AGENTS_MD)
    assert blob is not None
    assert operator_section(blob) == "Line one.\r\n$Id: keep $\r\nLine three."
    assert (await _log(git))[0][0] == "operator"
    # A second sync finds nothing to commit and fails nowhere.
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert report.commit is None
    assert report.restored == ()
    # The app commit of the whole tree also stores the bytes unchanged.
    (tree / "AGENTS.md").write_bytes(b"$Id: zz $\r\n")
    await git.commit(APP, "All")
    assert await git.blob("AGENTS.md") == b"$Id: zz $\r\n"


async def test_git_refuses_the_file_protocol(api: Api, tmp_path: Path) -> None:
    await api.flag(True)
    agent = await api.create(kind="code")
    git = api.git(agent)
    paths = api.service.paths(agent["id"])
    result = await asyncio.to_thread(
        subprocess.run,
        git.argv("ls-remote", f"file://{paths.git_dir}"),
        env=git.environment(),
        cwd=tmp_path,
        capture_output=True,
        check=False,
    )
    assert result.returncode != 0
    assert b"transport 'file' not allowed" in result.stderr
    with pytest.raises(GitError):
        await git.run("ls-remote", f"file://{paths.git_dir}")


async def test_git_refuses_branch_commands(api: Api) -> None:
    await api.flag(True)
    agent = await api.create(kind="code")
    git = api.git(agent)
    for args in (
        ("branch", "other"),
        ("checkout", "-b", "other"),
        ("switch", "-c", "other"),
        ("worktree", "add", "../x"),
        ("symbolic-ref", "HEAD", "refs/heads/other"),
        ("update-ref", "refs/heads/other", BRANCH_REF),
        ("reset", "--hard", "HEAD~1"),
        ("fetch", "origin"),
    ):
        with pytest.raises(BranchRefusedError):
            await git.run(*args)
    with pytest.raises(GitError):
        await git.run("commit", "--amend", "-m", "x")
    with pytest.raises(GitError):
        await git.run("config", "core.hooksPath", "/x")
    # The internal steps of commit_files are not open to run.
    head = await git.head()
    assert head is not None
    internal: list[tuple[str, ...]] = [
        ("hash-object", "-w", "--stdin"),
        ("read-tree", BRANCH_REF),
        ("update-index", "--add", "--cacheinfo", f"100644,{head},x"),
        ("write-tree",),
        ("commit-tree", head + "^{tree}", "-m", "x"),
    ]
    for step in internal:
        with pytest.raises(GitError) as info:
            await git.run(*step)
        assert info.value.code == "git_refused", step
    assert await git.branches() == [BRANCH_REF]


async def test_commit_refuses_a_repository_with_another_branch(api: Api) -> None:
    await api.flag(True)
    agent = await api.create(kind="code")
    git = api.git(agent)
    paths = api.service.paths(agent["id"])
    head = await git.head()
    assert head is not None
    (paths.git_dir / "refs" / "heads" / "other").write_text(head + "\n")
    with pytest.raises(BranchRefusedError):
        await git.commit(APP, "x")


# ------------------------------------------------------------ rendering


def test_an_old_core_with_a_model_allowlist_still_loads() -> None:
    """TASK-157: an agent.toml of the release before still has
    ``guardrails.models`` in ``[core]``. The production parse path loads it
    and drops the field."""
    defn = AgentDefinition.from_json(json.dumps(definition(kind="code")))
    old = core_data(defn)
    old["guardrails"]["models"] = [
        {"provider": "openai", "model": "gpt-6-luna", "max_input_usd_per_mtok": 2}
    ]
    text = toml_document({"core": old}).encode()
    table = core_of(text)
    assert table is not None
    assert table["guardrails"]["models"][0]["model"] == "gpt-6-luna"
    loaded = agents_store.parse_definition(json.dumps(definition_data(defn, table)))
    assert loaded == defn
    assert "models" not in core_data(loaded)["guardrails"]


def test_core_round_trips_hostile_text() -> None:
    hostile = 'quote " back \\ triple """ new\nline tab\t nul \x00 del \x7f é 🔥'
    defn = AgentDefinition.from_json(
        json.dumps(
            definition(
                name="Odd [name] = x",
                result={
                    "type": "structured",
                    "schema": {"type": "object", "x": [None, 1, hostile]},
                },
                on_failure={"mode": "fixed", "value": {"k": None, hostile: 1.5e-7}},
                models__chat={"provider": "openai", "model": hostile},
            )
        )
    )
    data = core_data(defn)
    parsed = tomllib.loads(toml_document(data))

    def without_none(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: without_none(v) for k, v in value.items() if v is not None}
        if isinstance(value, list):
            return [without_none(v) for v in value]
        return value

    assert parsed == without_none(data)
    assert json.loads(parsed["result"]["schema"])["x"] == [None, 1, hostile]
    assert parsed["models"]["chat"]["model"] == hostile
    # The same definition gives the same bytes.
    assert toml_document(core_data(defn)) == toml_document(data)
    # The core table of agent.toml gives the definition back.
    table = core_of(with_core(b'entry = "agent:handle"\n', defn))
    assert table is not None
    assert AgentDefinition.from_json(json.dumps(definition_data(defn, table))) == defn


# --------------------------------------------------------------- as root


@pytest.mark.skipif(
    os.geteuid() != 0, reason="needs root: the tree belongs to another UID"
)
async def test_tree_of_another_uid_works_with_safe_directory(tmp_path: Path) -> None:
    """On the live system the tree belongs to the outer UID of the agent,
    and git trusts it only through ``safe.directory`` (design-code-first
    5.3)."""
    from hagent_app.agents import store as agents_store  # noqa: PLC0415
    from hagent_app.storage import Database  # noqa: PLC0415

    uid = 64000
    db = await Database.open(tmp_path / "hagent.db")
    try:
        defn = AgentDefinition.from_json(json.dumps(definition(kind="code")))
        created = await db.run(lambda c: agents_store.create_agent(c, defn))

        async def owner(_agent_id: str) -> int:
            return uid

        service = RepoService(db, tmp_path / "agents", owner=owner)
        report = await service.sync(created.id)
        assert report is not None
        assert report.created
        paths = service.paths(created.id)
        for path in [paths.tree, *paths.tree.rglob("*")]:
            assert path.lstat().st_uid == uid, path
        assert paths.git_dir.stat().st_uid == 0
        git = service.git(created.id)
        assert not await git.dirty()
        (paths.tree / PYPROJECT).write_text("x")
        report = await service.sync(created.id)
        assert report is not None
        assert [r.path for r in report.restored] == [PYPROJECT]
        assert (paths.tree / PYPROJECT).stat().st_uid == uid
    finally:
        await db.close()


# ------------------------------------------------------- stale lock files


async def test_a_stale_main_lock_does_not_block_the_next_app_commit(
    api: Api,
) -> None:
    """TASK-227: a crash during ``update-ref`` of ``main`` leaves
    ``refs/heads/main.lock`` and ``index.lock``. The next sync removes them
    under the repository lock, and the operator commit of a new definition
    works."""
    agent = await api.create(kind="code")
    git = api.git(agent)
    git_dir = api.service.paths(agent["id"]).git_dir
    lock = git_dir / f"{BRANCH_REF}.lock"
    lock.write_text("0" * 40 + "\n")
    (git_dir / "index.lock").write_text("")
    count = len(await _log(git))
    await api.put(agent, budget={"daily_usd": 2.5})
    log = await _log(git)
    assert len(log) == count + 1
    assert log[0][0] == "operator"
    assert not lock.exists()
    assert not (git_dir / "index.lock").exists()


async def test_git_status_takes_no_index_lock(api: Api) -> None:
    """TASK-227: a read command takes no optional lock, so ``git status``
    outside the repository lock never holds ``index.lock`` (the sync may
    remove each lock file that it finds)."""
    agent = await api.create(kind="code")
    git = api.git(agent)
    assert git.environment()["GIT_OPTIONAL_LOCKS"] == "0"
    git_dir = api.service.paths(agent["id"]).git_dir
    (api.tree(agent) / "src" / "agent" / "__init__.py").write_text("X = 1\n")
    before = (git_dir / "index").stat().st_mtime_ns
    assert await git.changes()
    assert (git_dir / "index").stat().st_mtime_ns == before


class SlowGit:
    """A git that sleeps, and a spy of ``Process.wait``: each wait sets
    ``waiting``, sleeps ``delay`` seconds, then waits for real and records
    the exit code in ``waited``."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        slow = tmp_path / "slow-git"
        slow.write_text("#!/bin/sh\nexec sleep 3600\n")
        slow.chmod(0o755)
        for name in ("git", "tree", "home"):
            (tmp_path / name).mkdir()
        self.git = Git(
            tmp_path / "git",
            tmp_path / "tree",
            tmp_path / "home",
            git=str(slow),
            timeout=0.3,
        )
        self.started: list[asyncio.subprocess.Process] = []
        self.running = asyncio.Event()
        self.waiting = asyncio.Event()
        self.waited: list[int | None] = []
        self.delay = 0.0
        real_exec = asyncio.create_subprocess_exec
        real_wait = asyncio.subprocess.Process.wait

        async def spawn(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
            process = await real_exec(*args, **kwargs)
            self.started.append(process)
            self.running.set()
            return process

        async def wait(process: asyncio.subprocess.Process) -> int:
            self.waiting.set()
            await asyncio.sleep(self.delay)
            code = await real_wait(process)
            self.waited.append(code)
            return code

        monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
        monkeypatch.setattr(asyncio.subprocess.Process, "wait", wait)


async def test_a_cancelled_git_command_is_waited_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-228 AC4 and review M1: on a cancellation, ``Git._spawn`` kills
    git and waits for it before the cancellation reaches the caller. A
    second cancellation during that wait does not stop the wait. So the
    caller releases the repository lock only after git ended."""
    slow = SlowGit(tmp_path, monkeypatch)
    slow.delay = 0.3
    task = asyncio.create_task(slow.git.run("log", "--no-walk"))
    async with asyncio.timeout(10):
        await slow.running.wait()
        task.cancel()
        await slow.waiting.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert slow.waited, "the cancelled git was not waited for"
    assert slow.started[0].returncode is not None


async def test_a_timed_out_git_command_is_waited_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review mutation m: the time limit kills git and waits for it."""
    slow = SlowGit(tmp_path, monkeypatch)
    async with asyncio.timeout(10):
        with pytest.raises(GitError) as found:
            await slow.git.run("log")
    assert found.value.code == "git_timeout"
    assert slow.waited
    assert slow.started[0].returncode is not None


async def test_a_cancellation_during_the_timeout_wait_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review I3: a cancellation (the stop of the app) that comes while the
    time limit path waits for the killed git is not lost: the caller gets
    ``CancelledError``, not ``GitError``, after git ended."""
    slow = SlowGit(tmp_path, monkeypatch)
    slow.delay = 0.3
    task = asyncio.create_task(slow.git.run("log"))
    async with asyncio.timeout(10):
        await slow.waiting.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert slow.waited
    assert slow.started[0].returncode is not None


async def test_the_wait_for_a_killed_git_is_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Review M2: a git that does not end after the kill (a stuck file
    system) does not block the caller for good. The wait ends after its
    limit with an error log, and the caller raises its own error."""
    monkeypatch.setattr(git_module, "REAP_SECONDS", 0.2)
    slow = SlowGit(tmp_path, monkeypatch)
    # A finite delay: ``_reap`` keeps a cancellation, so a timeout cannot
    # end an unbounded wait. Without the limit the test then fails, and
    # does not hang.
    slow.delay = 5.0
    loop = asyncio.get_running_loop()
    start = loop.time()
    with pytest.raises(GitError) as found:
        await slow.git.run("log")
    assert loop.time() - start < 3.0
    assert found.value.code == "git_timeout"
    assert "did not end" in caplog.text


async def test_a_sync_with_no_stale_file_does_not_wait_for_a_backup(
    api: Api,
) -> None:
    """Review B1: each turn start runs the sync. With no stale lock file,
    the sync enters no write gate, so it returns at once during a backup
    pause. A stale lock file found during the pause waits for its end."""
    agent = await api.create(kind="code")
    await GIT_WRITES.pause(5)
    try:
        async with asyncio.timeout(2):
            report = await api.service.sync(agent["id"])
        assert report is not None
        assert report.commit is None
        lock = api.service.paths(agent["id"]).git_dir / "index.lock"
        lock.write_text("")
        task = asyncio.create_task(api.service.sync(agent["id"]))
        await asyncio.sleep(0.2)
        assert not task.done()
        assert lock.exists()
    finally:
        GIT_WRITES.resume()
    async with asyncio.timeout(5):
        await task
    assert not lock.exists()
