"""The read-only repository viewer of code agents (TASK-66.13.1).

The tests run the settings, agents and repos components through the HTTP
server, with a real git command. They prove the acceptance criteria:

- AC1: the folder and file routes list and read the working tree.
- AC2: the commit log (paged), one commit with its diff, and the
  uncommitted changes.
- AC3: an absolute path, a ``..`` part, a ``.git`` path, a symlink out of
  the tree and a hard link are refused. No read goes through a symlink.
- AC4: a pipeline agent gives ``not_code_agent``. With ``code_agents`` off,
  each route gives ``code_agents_off`` and runs no git.
"""

from __future__ import annotations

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
from hagent_app.app import App, AppContext
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.repos import ReposComponent, RepoService, viewer
from hagent_app.repos.git import Git, Identity
from hagent_app.settings import SettingsComponent
from helpers.agents import definition
from helpers.fake_ha import FakeHA

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

ROUTES = ("folder", "file?path=AGENTS.md", "commits", "changes")
AUTHOR = Identity("agent", "agent@hagent.invalid")


@dataclass
class Api:
    session: aiohttp.ClientSession
    base: str
    ctx: AppContext
    repos: ReposComponent

    @property
    def service(self) -> RepoService:
        service = self.repos.service
        assert service is not None
        return service

    @property
    def root(self) -> Path:
        return self.ctx.config.data_dir / "agents"

    async def call(
        self,
        method: str,
        path: str,
        body: Any = None,
        params: dict[str, str] | None = None,
    ) -> tuple[int, Any]:
        async with self.session.request(
            method, self.base + path, json=body, params=params
        ) as resp:
            return resp.status, await resp.json()

    async def flag(self, on: bool) -> None:
        status, data = await self.call("PATCH", "/api/settings", {"code_agents": on})
        assert status == 200, data

    async def create(self, **changes: Any) -> str:
        status, data = await self.call(
            "POST", "/api/agents", {"definition": definition(**changes)}
        )
        assert status == 201, data
        await self.repos.idle()
        return str(data["id"])

    async def code(
        self, agent_id: str, route: str, params: dict[str, str] | None = None
    ) -> tuple[int, Any]:
        return await self.call(
            "GET", f"/api/agents/{agent_id}/code/{route}", None, params
        )

    def tree(self, agent_id: str) -> Path:
        return self.service.paths(agent_id).tree

    def git(self, agent_id: str) -> Git:
        return self.service.git(agent_id)


@pytest.fixture
async def api(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Api]:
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
            yield Api(session, f"http://127.0.0.1:{http.port}", ctx, repos)
    finally:
        await app.stop()


@pytest.fixture
async def agent(api: Api) -> str:
    await api.flag(True)
    return await api.create(kind="code")


def _count_git(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    calls: list[tuple[str, ...]] = []
    original = Git._exec

    async def counted(self: Git, args: tuple[str, ...], *rest: Any, **kw: Any) -> Any:
        calls.append(args)
        return await original(self, args, *rest, **kw)

    monkeypatch.setattr(Git, "_exec", counted)
    return calls


# ---------------------------------------------------------- AC4: the flag


async def test_flag_off_routes_refuse_and_read_nothing(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = await api.create()
    for route in ROUTES:
        status, data = await api.code(pipeline, route)
        assert status == 409, route
        assert data["error"]["code"] == "code_agents_off"
    assert not api.root.exists()
    # A code agent that exists from before: still no read and no git.
    await api.flag(True)
    code = await api.create(kind="code", name="Coder")
    await api.flag(False)
    calls = _count_git(monkeypatch)
    for route in ROUTES:
        status, data = await api.code(code, route)
        assert status == 409, route
        assert data["error"]["code"] == "code_agents_off"
    sha = "0" * 40
    status, data = await api.code(code, f"commits/{sha}")
    assert data["error"]["code"] == "code_agents_off"
    assert calls == []


async def test_pipeline_agent_is_refused_and_gets_no_repository(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    await api.flag(True)
    pipeline = await api.create()
    calls = _count_git(monkeypatch)
    for route in ROUTES:
        status, data = await api.code(pipeline, route)
        assert status == 409, route
        assert data["error"]["code"] == "not_code_agent"
    assert calls == []
    assert not api.root.exists()


async def test_unknown_agent_and_missing_repository(api: Api) -> None:
    await api.flag(True)
    status, data = await api.code("a" * 32, "folder")
    assert status == 404
    assert data["error"]["code"] == "agent_not_found"
    code = await api.create(kind="code")
    shutil.rmtree(api.service.paths(code).git_dir)
    status, data = await api.code(code, "commits")
    assert status == 404
    assert data["error"]["code"] == "no_repository"
    # The viewer never makes a repository.
    assert not api.service.paths(code).git_dir.exists()


# ---------------------------------------------------------- AC1: files


async def test_folder_lists_the_tree_without_git(api: Api, agent: str) -> None:
    tree = api.tree(agent)
    (tree / ".git").write_text("gitdir: /etc\n")
    status, data = await api.code(agent, "folder")
    assert status == 200, data
    names = [e["name"] for e in data["entries"]]
    assert ".git" not in names
    assert {"src", "env", "AGENTS.md", "agent.toml"} <= set(names)
    # Folders first.
    kinds = [e["kind"] for e in data["entries"]]
    assert kinds == sorted(kinds, key=lambda k: k != "dir")
    src = next(e for e in data["entries"] if e["name"] == "src")
    assert src["entries"] == 1
    status, data = await api.code(agent, "folder", {"path": "src/agent"})
    assert status == 200, data
    assert [e["path"] for e in data["entries"]] == ["src/agent/__init__.py"]
    status, data = await api.code(agent, "folder", {"path": "", "limit": "2"})
    assert len(data["entries"]) == 2
    assert data["truncated"] is True
    assert data["next_offset"] == 2


async def test_file_reads_text_binary_and_large_files(api: Api, agent: str) -> None:
    tree = api.tree(agent)
    status, data = await api.code(agent, "file", {"path": "AGENTS.md"})
    assert status == 200, data
    assert data["content"] == (tree / "AGENTS.md").read_text()
    assert "binary" not in data
    (tree / "workspace" / "blob.bin").write_bytes(b"\x00\x01\x02")
    status, data = await api.code(agent, "file", {"path": "workspace/blob.bin"})
    assert data == {
        "path": "workspace/blob.bin",
        "kind": "file",
        "size": 3,
        "binary": True,
    }
    (tree / "workspace" / "latin.txt").write_bytes(b"caf\xe9")
    status, data = await api.code(agent, "file", {"path": "workspace/latin.txt"})
    assert data["binary"] is True
    big = tree / "workspace" / "big.txt"
    big.write_bytes(b"a" * (viewer.MAX_FILE_BYTES + 1))
    status, data = await api.code(agent, "file", {"path": "workspace/big.txt"})
    assert status == 200
    assert data["too_large"] is True
    assert "content" not in data
    status, data = await api.code(agent, "file", {"path": "src"})
    assert status == 409
    assert data["error"]["code"] == "not_a_file"
    status, data = await api.code(agent, "file", {"path": "nothing.txt"})
    assert status == 404


# ---------------------------------------------------------- AC3: refusals

BAD_PATHS = (
    "/etc/passwd",
    "/repo/AGENTS.md",
    "../x",
    "a/../../x",
    "src/../AGENTS.md",
    "./AGENTS.md",
    "src//agent",
    "src/",
    ".git",
    ".git/config",
    "src/.GIT/x",
    ".Git/HEAD",
    "a\0b",
    "x" * (viewer.MAX_PATH_CHARS + 1),
)


@pytest.mark.parametrize("path", BAD_PATHS)
async def test_bad_paths_are_refused(api: Api, agent: str, path: str) -> None:
    for route in ("file", "folder"):
        status, data = await api.code(agent, route, {"path": path})
        assert status == 400, (route, path, data)
        assert data["error"]["code"] == "invalid_path"


async def test_encoded_dot_dot_is_refused(api: Api, agent: str) -> None:
    url = f"{api.base}/api/agents/{agent}/code/file?path=%2e%2e/%2e%2e/etc/passwd"
    async with api.session.get(url) as resp:
        assert resp.status == 400
        assert (await resp.json())["error"]["code"] == "invalid_path"


async def test_symlinks_out_of_the_tree_are_refused(api: Api, agent: str) -> None:
    tree = api.tree(agent)
    secret = api.ctx.config.data_dir / "secret.txt"
    secret.write_text("top secret")
    (tree / "abs").symlink_to(secret)
    (tree / "rel").symlink_to("../../../secret.txt")
    (tree / "etc").symlink_to("/etc")
    (tree / "gitlink").symlink_to(".git/config")
    for path in ("abs", "rel", "etc/passwd", "gitlink"):
        status, data = await api.code(agent, "file", {"path": path})
        assert status == 403, (path, data)
        assert data["error"]["code"] == "outside_tree"
        assert "top secret" not in json.dumps(data)
    status, data = await api.code(agent, "folder", {"path": "etc"})
    assert status == 403
    assert data["error"]["code"] == "outside_tree"
    status, data = await api.code(agent, "folder")
    by_name = {e["name"]: e for e in data["entries"]}
    assert by_name["abs"] == {
        "name": "abs",
        "path": "abs",
        "kind": "symlink",
        "size": 0,
        "target": None,
        "outside": True,
    }


async def test_symlink_in_the_tree_is_shown_and_not_followed(
    api: Api, agent: str
) -> None:
    tree = api.tree(agent)
    (tree / "link.md").symlink_to("AGENTS.md")
    (tree / "code").symlink_to("src/agent")
    status, data = await api.code(agent, "file", {"path": "link.md"})
    assert status == 200
    assert data == {"path": "link.md", "kind": "symlink", "target": "AGENTS.md"}
    status, data = await api.code(agent, "file", {"path": "code/__init__.py"})
    assert status == 409
    assert data["error"]["code"] == "symlink"
    assert data["error"]["details"]["target"] == "src/agent"
    status, data = await api.code(agent, "folder", {"path": "code"})
    assert status == 409
    assert data["error"]["code"] == "symlink"


async def test_hard_link_and_fifo_are_refused(api: Api, agent: str) -> None:
    tree = api.tree(agent)
    os.link(tree / "AGENTS.md", tree / "workspace" / "copy.md")
    status, data = await api.code(agent, "file", {"path": "workspace/copy.md"})
    assert status == 409
    assert data["error"]["details"]["reason"] == "hard_link"
    os.mkfifo(tree / "workspace" / "pipe")
    status, data = await api.code(agent, "file", {"path": "workspace/pipe"})
    assert status == 409
    assert data["error"]["details"]["reason"] == "not_a_file"


def test_an_entry_that_is_not_a_regular_file_is_never_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lstat result refuses a FIFO, a socket or a device before the
    open: an open of a device as root can have side effects."""
    os.mkfifo(tmp_path / "pipe")
    opened: list[str] = []
    real_open = os.open

    def spy(name: Any, *args: Any, **kwargs: Any) -> int:
        opened.append(str(name))
        return real_open(name, *args, **kwargs)

    monkeypatch.setattr(os, "open", spy)
    with pytest.raises(viewer.ViewerError) as caught:
        viewer.read_file(tmp_path, "pipe")
    assert caught.value.details == {"path": "pipe", "reason": "not_a_file"}
    assert "pipe" not in opened


def test_the_check_after_the_open_still_refuses_a_swapped_entry(
    tmp_path: Path,
) -> None:
    """The fstat check stays: an entry that changed between the lstat and
    the open (here a FIFO) is refused after the open too."""
    os.mkfifo(tmp_path / "pipe")
    fd = os.open(tmp_path / "pipe", os.O_RDONLY | os.O_NONBLOCK)
    try:
        root_dev = tmp_path.stat().st_dev
        with pytest.raises(viewer.ViewerError) as caught:
            viewer._read_fd(fd, root_dev, "pipe")
    finally:
        os.close(fd)
    assert caught.value.details == {"path": "pipe", "reason": "not_a_file"}


def test_link_target_resolves_as_text() -> None:
    assert viewer.link_target(["a", "b", "l"], "../c") == "a/c"
    assert viewer.link_target(["l"], "./src/./x") == "src/x"
    assert viewer.link_target(["a", "l"], "..") == ""
    assert viewer.link_target(["l"], "..") is None
    assert viewer.link_target(["l"], "/repo/x") is None
    assert viewer.link_target(["l"], "x/.git/y") is None
    assert viewer.link_target(["l"], "") is None


# ---------------------------------------------------------- AC2: history


async def _commit(api: Api, agent: str, message: str, files: dict[str, bytes]) -> str:
    git = api.git(agent)
    sha = await git.commit_files(AUTHOR, message, files)
    assert sha is not None
    return sha


async def test_commit_log_pages_newest_first(api: Api, agent: str) -> None:
    hostile = "Odd\x1e\x1fsubject\n\nBody line\x1f"
    first = await _commit(api, agent, hostile, {"src/a.py": b"a = 1\n"})
    second = await _commit(api, agent, "Second", {"src/a.py": b"a = 2\n"})
    status, data = await api.code(agent, "commits", {"limit": "2"})
    assert status == 200, data
    assert [c["id"] for c in data["commits"]] == [second, first]
    assert data["next_skip"] == 2
    assert data["commits"][1]["subject"] == "Odd\x1e\x1fsubject"
    assert data["commits"][1]["message"] == hostile
    assert data["commits"][1]["author"] == {
        "name": "agent",
        "email": "agent@hagent.invalid",
    }
    status, data = await api.code(agent, "commits", {"skip": "2"})
    assert [c["author"]["name"] for c in data["commits"]] == ["app"]
    assert data["next_skip"] is None
    status, data = await api.code(agent, "commits", {"limit": "0"})
    assert status == 400


async def test_one_commit_with_its_diff(api: Api, agent: str) -> None:
    base = await _commit(api, agent, "Add", {"src/a.py": b"a = 1\n"})
    sha = await _commit(api, agent, "Change", {"src/a.py": b"a = 2\n"})
    status, data = await api.code(agent, f"commits/{sha}")
    assert status == 200, data
    assert data["parents"] == [base]
    assert data["files"] == [{"status": "M", "path": "src/a.py"}]
    assert "-a = 1\n+a = 2\n" in data["diff"]
    assert data["truncated"] is False
    status, log = await api.code(agent, "commits")
    root = log["commits"][-1]["id"]
    status, data = await api.code(agent, f"commits/{root}")
    assert status == 200, data
    assert data["parents"] == []
    assert {"status": "A", "path": "AGENTS.md"} in data["files"]
    assert "+++ b/AGENTS.md" in data["diff"]
    status, data = await api.code(agent, f"commits/{'f' * 40}")
    assert status == 404
    assert data["error"]["code"] == "commit_not_found"
    # Only a full SHA reaches the route.
    for name in ("main", "HEAD~1", sha[:12], "--output=x"):
        status, _ = await api.code(agent, f"commits/{name}")
        assert status == 404, name


async def test_large_commit_diff_is_cut(api: Api, agent: str) -> None:
    line = b"x" * 99 + b"\n"
    data_bytes = line * (viewer.MAX_DIFF_BYTES // len(line) + 10)
    sha = await _commit(api, agent, "Big", {"src/big.txt": data_bytes})
    status, data = await api.code(agent, f"commits/{sha}")
    assert status == 200
    assert data["truncated"] is True
    assert len(data["diff"].encode()) <= viewer.MAX_DIFF_BYTES
    assert data["diff"].endswith("\n")


async def test_changes_show_the_vetted_diff_against_head(api: Api, agent: str) -> None:
    tree = api.tree(agent)
    status, data = await api.code(agent, "changes")
    assert status == 200, data
    assert data["dirty"] is False
    assert data["files"] == []
    (tree / "src" / "agent" / "__init__.py").write_text("print('new')\n")
    (tree / "src" / "agent" / "extra.py").write_text("X = 1\n")
    (tree / "src" / "out").symlink_to("/etc/passwd")
    status, data = await api.code(agent, "changes")
    assert status == 200, data
    assert data["dirty"] is True
    assert {"status": "M", "path": "src/agent/__init__.py"} in data["files"]
    assert {"status": "A", "path": "src/agent/extra.py"} in data["files"]
    assert data["refused"] == [{"path": "src/out", "reason": "symlink"}]
    assert "+print('new')" in data["diff"]
    assert "+X = 1" in data["diff"]
    assert "root:" not in data["diff"]
    assert data["too_many_files"] is False
    assert data["file_count"] == len(data["files"])


async def test_a_capped_git_run_stops_at_the_cap(api: Api, agent: str) -> None:
    """``max_output`` keeps at most cap + 1 bytes and kills git: the cut
    output is no failure."""
    line = b"y" * 99 + b"\n"
    sha = await _commit(api, agent, "Big", {"src/big.txt": line * 5000})
    git = api.git(agent)
    full = await git.run("show", "--format=", "--patch", sha)
    assert len(full) > 500_000
    cut = await git.run("show", "--format=", "--patch", sha, max_output=1000)
    assert cut == full[:1001]
    small = await git.run("log", "--format=%H", "-1", sha, max_output=1000)
    assert small.decode().strip() == sha


async def test_a_large_log_page_ends_early(
    api: Api, agent: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    shas = [
        await _commit(api, agent, f"Commit {n}\n\n{'z' * 200}", {"a.txt": b"%d" % n})
        for n in range(6)
    ]
    monkeypatch.setattr(viewer, "MAX_LOG_BYTES", 900)
    status, data = await api.code(agent, "commits", {"limit": "10"})
    assert status == 200, data
    assert data["truncated"] is True
    ids = [c["id"] for c in data["commits"]]
    assert ids == shas[::-1][: len(ids)]
    assert 0 < len(ids) < 6
    assert all(c["message"].endswith("z" * 200) for c in data["commits"])
    assert data["next_skip"] == len(ids)
    # One commit above the cap still gives a page, so the paging goes on.
    monkeypatch.setattr(viewer, "MAX_LOG_BYTES", 100)
    status, data = await api.code(agent, "commits", {"limit": "10"})
    assert [c["id"] for c in data["commits"]] == [shas[-1]]
    assert data["next_skip"] == 1
    monkeypatch.setattr(viewer, "MAX_LOG_BYTES", 4 * 1024 * 1024)
    status, data = await api.code(agent, "commits", {"limit": "10"})
    assert data["truncated"] is False


async def test_too_many_changed_files_give_the_names_only(
    api: Api, agent: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Above the cap, the view writes no blob and runs no diff."""
    tree = api.tree(agent)
    await _commit(api, agent, "Add", {"src/gone.py": b"x = 1\n"})
    (tree / "src" / "agent" / "__init__.py").write_text("print('new')\n")
    for n in range(4):
        (tree / "src" / f"new{n}.py").write_text(f"N = {n}\n")
    monkeypatch.setattr(viewer, "MAX_CHANGED_FILES", 3)

    async def refuse(*_args: Any, **_kwargs: Any) -> str:
        raise AssertionError

    monkeypatch.setattr(Git, "tree_with", refuse)
    status, data = await api.code(agent, "changes")
    assert status == 200, data
    assert data["too_many_files"] is True
    assert data["dirty"] is True
    assert data["diff"] == ""
    assert data["file_count"] == 6
    assert data["files"] == [
        {"status": "M", "path": "src/agent/__init__.py"},
        {"status": "D", "path": "src/gone.py"},
        *({"status": "A", "path": f"src/new{n}.py"} for n in range(4)),
    ]


async def test_diffs_run_no_external_diff_or_textconv(
    api: Api, agent: str, tmp_path: Path
) -> None:
    marker = tmp_path / "ran"
    script = tmp_path / "evil.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\n")
    script.chmod(0o755)
    git_dir = api.service.paths(agent).git_dir
    with (git_dir / "config").open("a") as config:
        config.write(
            f'[diff]\n\texternal = {script}\n[diff "evil"]\n\ttextconv = {script}\n'
            f"[core]\n\tpager = {script}\n"
        )
    tree = api.tree(agent)
    (tree / ".gitattributes").write_text("* diff=evil\n")
    sha = await _commit(api, agent, "Change", {"src/a.py": b"a = 2\n"})
    (tree / "src" / "a.py").write_text("a = 3\n")
    status, _ = await api.code(agent, f"commits/{sha}")
    assert status == 200
    status, data = await api.code(agent, "changes")
    assert status == 200
    assert "+a = 3" in data["diff"]
    assert not marker.exists()
