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
from hagent_app.agents.definition import AgentDefinition
from hagent_app.app import App, AppContext
from hagent_app.config import Config
from hagent_app.envs import template
from hagent_app.http import ChangeEvent, HttpServer
from hagent_app.repos import ReposComponent, RepoService
from hagent_app.repos.git import APP, BRANCH_REF, BranchRefusedError, Git, GitError
from hagent_app.repos.render import (
    CORE,
    LOCK,
    OPERATOR_FILE,
    PROTECTED_PATHS,
    PYPROJECT,
    core_data,
    protected_files,
    toml_document,
)
from hagent_app.settings import SettingsComponent
from helpers.agents import definition
from helpers.fake_ha import FakeHA

GIT = shutil.which("git") or "git"
pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

LAYOUT = {
    ".agents/skills/.gitkeep",
    ".gitignore",
    "AGENTS.md",
    "OPERATOR.md",
    "agent.toml",
    "core.toml",
    "env/pyproject.toml",
    "env/uv.lock",
    "knowledge/.gitkeep",
    "requests/.gitkeep",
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
        status, data = await self.call("PATCH", "/api/settings", {"code_agents": on})
        assert status == 200, data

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
    agents = AgentsComponent(http.events, code_agents=settings.code_agents)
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


async def test_flag_off_refuses_code_agents_and_changes_nothing(api: Api) -> None:
    status, data = await api.call(
        "POST", "/api/agents", {"definition": definition(kind="code")}
    )
    assert status == 409
    assert data["error"]["code"] == "code_agents_off"
    # A pipeline agent works as before: no repository, no git.
    agent = await api.create()
    assert agent["definition"]["kind"] == "pipeline"
    assert agent["definition"]["operator_instructions"] is None
    agent = await api.put(agent, instructions="Keep the rooms cool.")
    assert agent["version"] == 2
    await api.repos.idle()
    assert not api.root.exists()
    assert [e.action for e in api.events if e.topic == "agents"] == [
        "created",
        "updated",
    ]
    status, data = await api.call("GET", "/api/settings")
    assert data["settings"]["code_agents"] is None
    assert data["defaults"]["code_agents"] is False


async def test_flag_on_pipeline_agents_still_get_no_repository(api: Api) -> None:
    await api.flag(True)
    agent = await api.create()
    await api.put(agent, instructions="Other text.")
    assert not api.root.exists()


async def test_flag_off_refuses_a_copy_of_a_code_agent(api: Api) -> None:
    await api.flag(True)
    agent = await api.create(kind="code")
    await api.flag(False)
    status, data = await api.call("POST", f"/api/agents/{agent['id']}/copy", {})
    assert status == 409
    assert data["error"]["code"] == "code_agents_off"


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
    assert (tree / "AGENTS.md").read_text() == "Control the heating.\n"
    operator = (tree / OPERATOR_FILE).read_text()
    assert operator.endswith("Never set a flow temperature above 60 °C.\n")
    core = tomllib.loads((tree / CORE).read_text())
    assert core["kind"] == "code"
    assert core["name"] == "Heating"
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
    assert tomllib.loads((tree / CORE).read_text())["budget"]["daily_usd"] == 2.5
    changed = await git.text("log", "-1", "--name-only", "--format=", BRANCH_REF)
    assert changed.split() == [CORE]
    # The index of the repository holds the new blob, so the tree is clean.
    assert not await git.dirty()

    agent = await api.put(agent, operator_instructions="Ask before you heat.")
    log = await _log(git)
    assert log[0][0] == "operator"
    assert (tree / OPERATOR_FILE).read_text().endswith("Ask before you heat.\n")
    changed = await git.text("log", "-1", "--name-only", "--format=", BRANCH_REF)
    assert changed.split() == [OPERATOR_FILE]

    # The instructions are the first text of AGENTS.md only: the agent owns
    # AGENTS.md after the first commit. A change makes no commit.
    count = len(log)
    await api.put(agent, instructions="New text.")
    assert len(await _log(git)) == count
    assert (tree / "AGENTS.md").read_text() == "Keep the rooms warm.\n"
    assert await api.service.events(agent["id"]) == []


async def test_operator_commit_holds_no_agent_work(api: Api) -> None:
    await api.flag(True)
    agent = await api.create(kind="code")
    tree = api.tree(agent)
    (tree / "src/agent/__init__.py").write_text("def handle(i):\n    return 1\n")
    (tree / "knowledge/notes.md").write_text("A note.\n")
    await api.put(agent, budget={"daily_usd": 1.0})
    git = api.git(agent)
    changed = await git.text("log", "-1", "--name-only", "--format=", BRANCH_REF)
    assert changed.split() == [CORE]
    assert await git.dirty()


# ----------------------------------------------------- protected files


async def test_changed_protected_file_is_restored_and_recorded(api: Api) -> None:
    await api.flag(True)
    agent = await api.create(kind="code")
    tree = api.tree(agent)
    approved = (tree / CORE).read_bytes()
    (tree / CORE).write_text("budget = { daily_usd = 1000 }\n")
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert [(r.path, r.reason) for r in report.restored] == [(CORE, "changed")]
    assert report.commit is None
    assert (tree / CORE).read_bytes() == approved
    events = await api.service.events(agent["id"])
    assert [(e["kind"], e["path"], e["detail"]["reason"]) for e in events] == [
        ("protected_file_restored", CORE, "changed")
    ]
    assert len(await _log(api.git(agent))) == 1
    # A second sync finds nothing.
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert report.restored == ()


async def test_links_and_folders_in_place_of_protected_files(api: Api) -> None:
    """Section 5.4: no symlink, no hard link, regular files only."""
    await api.flag(True)
    agent = await api.create(kind="code")
    tree = api.tree(agent)
    approved = {p: (tree / p).read_bytes() for p in PROTECTED_PATHS}
    secret = api.ctx.config.data_dir / "options.json"
    secret.write_text('{"secret": "app-secret-value"}')
    outside = api.ctx.config.data_dir / "outside"
    outside.mkdir()
    (outside / "pyproject.toml").write_text("app-secret-value")
    (outside / "uv.lock").write_text("app-secret-value")

    (tree / CORE).unlink()
    (tree / CORE).symlink_to(secret)
    (tree / OPERATOR_FILE).unlink()
    os.link(secret, tree / OPERATOR_FILE)
    shutil.rmtree(tree / "env")
    (tree / "env").symlink_to(outside, target_is_directory=True)

    report = await api.service.sync(agent["id"])
    assert report is not None
    reasons = {r.path: r.reason for r in report.restored}
    assert reasons == {
        CORE: "symlink",
        OPERATOR_FILE: "hard_link",
        PYPROJECT: "symlink",
        # The restore of env/pyproject.toml made env/ a real folder again.
        LOCK: "missing",
    }
    for path, data in approved.items():
        assert not (tree / path).is_symlink()
        assert (tree / path).read_bytes() == data
    assert not (tree / "env").is_symlink()
    # The app files stay as they were, and no event holds their content.
    assert secret.read_text() == '{"secret": "app-secret-value"}'
    assert (outside / "uv.lock").read_text() == "app-secret-value"
    events = await api.service.events(agent["id"])
    assert "app-secret-value" not in json.dumps(events)
    assert not await api.git(agent).dirty()


async def test_folder_and_fifo_in_place_of_protected_files(api: Api) -> None:
    await api.flag(True)
    agent = await api.create(kind="code")
    tree = api.tree(agent)
    approved = (tree / CORE).read_bytes()
    (tree / CORE).unlink()
    (tree / CORE).mkdir()
    (tree / CORE / "x").write_text("x")
    (tree / OPERATOR_FILE).unlink()
    os.mkfifo(tree / OPERATOR_FILE)
    (tree / LOCK).unlink()
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert {r.path: r.reason for r in report.restored} == {
        CORE: "not_a_file",
        OPERATOR_FILE: "not_a_file",
        LOCK: "missing",
    }
    assert (tree / CORE).read_bytes() == approved
    assert (tree / OPERATOR_FILE).is_file()


async def test_wrong_mode_of_a_protected_file_is_restored(api: Api) -> None:
    await api.flag(True)
    agent = await api.create(kind="code")
    tree = api.tree(agent)
    approved = (tree / CORE).read_bytes()
    (tree / CORE).chmod(0o755)
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert [(r.path, r.reason) for r in report.restored] == [(CORE, "mode")]
    assert stat.S_IMODE((tree / CORE).stat().st_mode) == 0o600
    assert (tree / CORE).read_bytes() == approved
    assert not await api.git(agent).dirty()


async def test_new_bytes_and_a_wrong_mode_give_the_reason_changed(
    api: Api,
) -> None:
    """N2 of the task-66.2 re-review: the reason ``mode`` does not hide a
    change of the bytes. The event records both reasons."""
    await api.flag(True)
    agent = await api.create(kind="code")
    tree = api.tree(agent)
    approved = (tree / CORE).read_bytes()
    (tree / CORE).write_text("budget = { daily_usd = 1000 }\n")
    (tree / CORE).chmod(0o644)
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert [(r.path, r.reason, r.also) for r in report.restored] == [
        (CORE, "changed", ("mode",))
    ]
    assert (tree / CORE).read_bytes() == approved
    assert stat.S_IMODE((tree / CORE).stat().st_mode) == 0o600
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
    blob of core.toml. The next sync updates the index entry, so a plain
    ``git commit`` cannot store the old content.
    """
    await api.flag(True)
    agent = await api.create(kind="code")
    git = api.git(agent)
    tree = api.tree(agent)
    paths = api.service.paths(agent["id"])
    head = await git.head()
    assert head is not None
    old_index = await _index_sha(git, CORE)
    monkeypatch.setattr(
        api.service, "_git", lambda p: _LockedIndexGit(p.git_dir, p.tree, p.home)
    )

    # commit_files on its own: the update of the real index fails, and the
    # method returns the new commit.
    locked = api.service.git(agent["id"])
    new = await locked.commit_files(APP, "Bytes", {CORE: b"x = 1\n"})
    assert new is not None
    assert await git.head() == new
    assert await _index_sha(git, CORE) == old_index
    (paths.git_dir / "index.lock").unlink()

    # The sync: it commits the approved content of the new definition, and
    # the lock stays during the index update and the index check.
    caplog.clear()
    agent = await api.put(agent, budget={"daily_usd": 2.5})
    assert "cannot sync" not in caplog.text
    approved = protected_files(
        AgentDefinition.from_json(json.dumps(agent["definition"])), template()
    )
    assert await git.blob(CORE) == approved[CORE]
    assert (await _log(git))[0][0] == "operator"
    assert await git.text("rev-parse", f"{BRANCH_REF}~2") == head + "\n"
    assert await _index_sha(git, CORE) == old_index
    assert (tree / CORE).read_bytes() == approved[CORE]
    assert await git.dirty()

    # The lock is gone: the next sync updates the index entry and commits
    # nothing.
    (paths.git_dir / "index.lock").unlink()
    monkeypatch.undo()
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert report.commit is None
    assert report.restored == ()
    assert await _index_sha(git, CORE) == await _main_sha(git, CORE)
    assert not await git.dirty()
    # A plain commit now finds nothing to commit for core.toml.
    staged = await git.text("diff", "--cached", "--name-only", BRANCH_REF)
    assert staged == ""


async def test_sync_repairs_an_index_entry_that_the_agent_staged(api: Api) -> None:
    """Staged bytes of a protected file never stay in the index."""
    await api.flag(True)
    agent = await api.create(kind="code")
    git = api.git(agent)
    tree = api.tree(agent)
    approved = (tree / CORE).read_bytes()
    (tree / CORE).write_text("budget = { daily_usd = 1000 }\n")
    await git.run("add", "--", CORE)
    (tree / CORE).write_bytes(approved)
    assert await _index_sha(git, CORE) != await _main_sha(git, CORE)
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert report.restored == ()
    assert await _index_sha(git, CORE) == await _main_sha(git, CORE)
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
    old_core = await git.blob(CORE)
    monkeypatch.setattr(_RacingGit, "raced", None)
    monkeypatch.setattr(
        api.service, "_git", lambda p: _RacingGit(p.git_dir, p.tree, p.home)
    )
    caplog.clear()
    agent = await api.put(agent, budget={"daily_usd": 2.5})
    raced = _RacingGit.raced
    assert raced is not None
    # update-ref refused to move main: it keeps the concurrent commit and
    # the old core.toml, and the sync failed.
    assert "cannot sync" in caplog.text
    assert await git.head() == raced
    assert await git.blob(CORE) == old_core
    assert (await _log(git))[0] == ("app", "app", "Race")

    # The next sync commits the approved content on top of the race commit.
    monkeypatch.setattr(api.service, "_git", lambda p: Git(p.git_dir, p.tree, p.home))
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert report.commit is not None
    approved = protected_files(
        AgentDefinition.from_json(json.dumps(agent["definition"])), template()
    )
    assert await git.blob(CORE) == approved[CORE]
    parent = await git.text("rev-parse", report.commit + "^")
    assert parent.strip() == raced
    assert await _index_sha(git, CORE) == await _main_sha(git, CORE)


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
    (tree / CORE).write_text("budget = { daily_usd = 1000 }\n")
    new = await git.commit_files(APP, "Bytes", {CORE: b"x = 1\n"})
    assert new is not None
    assert await git.head() == new
    assert await git.blob(CORE) == b"x = 1\n"
    parent = await git.text("rev-parse", new + "^")
    assert parent.strip() == head
    changed = await git.text("log", "-1", "--name-only", "--format=", BRANCH_REF)
    assert changed.split() == [CORE]
    staged = await git.text("diff", "--cached", "--name-only", BRANCH_REF)
    assert staged.split() == ["knowledge/notes.md"]
    # The same bytes again make no commit.
    assert await git.commit_files(APP, "Again", {CORE: b"x = 1\n"}) is None
    assert await git.head() == new
    # No temporary index stays in the git directory.
    paths = api.service.paths(agent["id"])
    assert not list(paths.git_dir.glob("index.hagent-*"))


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
    # the operator commit of core.toml and the index check), a restore, the
    # dirty check, a diff and a full commit (add and commit).
    agent = await api.put(agent, budget={"daily_usd": 3.0})
    (tree / OPERATOR_FILE).write_text("changed")
    report = await api.service.sync(agent["id"])
    assert report is not None
    assert [r.path for r in report.restored] == [OPERATOR_FILE]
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
        f"{CORE} working-tree-encoding=UTF-16\n"
        f"{OPERATOR_FILE} ident text eol=lf\n"
    )
    agent = await api.put(
        agent,
        budget={"daily_usd": 4.0},
        operator_instructions="Line one.\r\n$Id: keep $\r\nLine three.",
    )
    approved = protected_files(
        AgentDefinition.from_json(json.dumps(agent["definition"])), template()
    )
    assert b"\r\n" in approved[OPERATOR_FILE]
    for path in (CORE, OPERATOR_FILE):
        assert await git.blob(path) == approved[path], path
        assert (tree / path).read_bytes() == approved[path], path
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


def test_core_toml_round_trips_hostile_text() -> None:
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
                guardrails={
                    "models": [
                        {
                            "provider": "openai",
                            "model": hostile,
                            "max_input_usd_per_mtok": 1,
                        }
                    ]
                },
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
    assert parsed["guardrails"]["models"][0]["model"] == hostile
    # The same definition gives the same bytes.
    assert toml_document(core_data(defn)) == toml_document(data)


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
        (paths.tree / CORE).write_text("x")
        report = await service.sync(created.id)
        assert report is not None
        assert [r.path for r in report.restored] == [CORE]
        assert (paths.tree / CORE).stat().st_uid == uid
    finally:
        await db.close()
