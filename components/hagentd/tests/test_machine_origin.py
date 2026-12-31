"""TASK-299.1: hagent as the git origin of a machine repository.

``git`` is the real one, with the variables of a machine. ``helpers/git_host.py`` stands
for GitHub, and a local folder for the machine. No test reaches a real machine.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import logging
import math
import os
import shutil
import subprocess
import types
from collections.abc import AsyncIterator, Callable, Coroutine, Generator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any, cast

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import AgentReader, store
from hagent_app.agents.definition import (
    AgentDefinition,
    MachineRepoSettings,
    RemoteSettings,
)
from hagent_app.backup.gate import GIT_WRITES
from hagent_app.http.server import HttpServer
from hagent_app.machine import origin as origin_module
from hagent_app.machine.browse import Reader
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.machine.client_dir import env_text
from hagent_app.machine.mirror import Mirror
from hagent_app.machine.origin import MARK, REPLACED, STAGE
from hagent_app.machine.repo_api import RepoApi
from hagent_app.machine.repos import MachineRepos, RepoError, key_of
from hagent_app.maintenance.gate import RunGate
from hagent_app.repos.git import Git, GitError
from hagent_app.repos.push import PushOptions, RemotePusher, Revision
from hagent_app.repos.remote import PushSecret
from hagent_app.repos.serve import RECEIVE, UPLOAD, GitHttp
from hagent_app.repos.store import GitStore
from hagent_app.repos.wire import HEADS, ZERO, packet
from hagent_app.storage import Database
from helpers.agents import definition
from helpers.fake_git import FakeGit
from helpers.fake_incus import short_dir
from helpers.git_host import TOKEN, GitHost, git_host
from helpers.wait import HANG_SECONDS, wait_until
from test_machine_mirror import LocalReader
from yarl import URL

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="no git")

REPO = "work"
PROFILE = (
    Path(__file__).parents[2] / "default-template/image/rootfs/etc/profile.d/hagent.sh"
)


@dataclass
class Done:
    code: int
    out: str
    err: str

    def ok(self) -> str:
        assert self.code == 0, self.err
        return self.out.strip()

    def refused(self, *texts: str) -> None:
        assert self.code != 0, self.out
        for text in texts:
            assert text in self.err, self.err


def run(folder: Path, env: dict[str, str], *command: str, data: bytes = b"") -> Done:
    done = subprocess.run(  # noqa: S603 - a command of the test
        command,
        cwd=folder,
        env=env,
        input=data,
        capture_output=True,
        timeout=180,
        check=False,
    )
    return Done(done.returncode, done.stdout.decode(), done.stderr.decode())


def variables(port: int, proxy: int) -> str:
    """``/hagent/run/env`` with the ports of the test."""
    return env_text().replace("3180", str(port)).replace("3128", str(proxy))


@dataclass
class Machine:
    """One agent: its folder, its channel and the variables of its machine."""

    agent_id: str
    root: Path
    port: int
    variables: str
    outputs: list[str] = field(default_factory=list)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/git/{REPO}.git"

    @property
    def work(self) -> Path:
        return self.root / "work"

    @property
    def env(self) -> dict[str, str]:
        return {
            "PATH": os.environ["PATH"],
            "HOME": str(self.root),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            **{
                f"GIT_{who}_{what}": value
                for who in ("AUTHOR", "COMMITTER")
                for what, value in (("NAME", "t"), ("EMAIL", "t@example.invalid"))
            },
            **dict(line.split("=", 1) for line in self.variables.splitlines()),
        }

    async def git(self, *args: str, at: Path | None = None) -> Done:
        done = await asyncio.to_thread(run, at or self.work, self.env, "git", *args)
        self.outputs.append(done.out + done.err)
        return done

    async def start(self, *, commit: bool = True) -> None:
        """A new repository with the origin."""
        self.work.mkdir(parents=True, exist_ok=True)
        (await self.git("init", "-q", "--initial-branch=main")).ok()
        (await self.git("remote", "add", "origin", self.url)).ok()
        if commit:
            await self.commit("first")

    async def clone(self) -> None:
        (await self.git("clone", "-q", self.url, str(self.work), at=self.root)).ok()

    async def commit(self, name: str) -> str:
        (self.work / name).write_text(name)
        (await self.git("add", name)).ok()
        (await self.git("commit", "-q", "-m", name)).ok()
        return (await self.git("rev-parse", "HEAD")).ok()

    async def remote_branches(self) -> dict[str, str]:
        text = await self.git(
            "for-each-ref", "--format=%(refname:lstrip=3) %(objectname)", "refs/remotes"
        )
        found = dict(line.split(" ") for line in text.ok().splitlines())
        found.pop("HEAD", None)
        return found


@dataclass
class World:
    db: Database
    repos: MachineRepos
    host: GitHost
    root: Path
    data: Path
    gate: RunGate
    server: ChannelServer
    machines: list[Machine] = field(default_factory=list)
    secret: PushSecret | None = field(
        default_factory=lambda: PushSecret("token", TOKEN)
    )
    proxied: list[str] = field(default_factory=list)

    @property
    def one(self) -> Machine:
        return self.machines[0]

    def key(self, machine: Machine | None = None) -> str:
        return key_of((machine or self.one).agent_id, REPO)

    async def set(
        self,
        machine: Machine | None = None,
        *,
        remote: str | None = REPO,
        way: Any = "origin",
        push: bool = True,
        allow_public: bool = False,
    ) -> None:
        """What a save of the operator does."""
        # The definition takes only an address of GitHub, so skip its check.
        url = None if remote is None else self.host.url(remote)
        settings = MachineRepoSettings.model_construct(
            way=way,
            remote=None
            if url is None
            else RemoteSettings.model_construct(
                url=url, push=push, allow_public=allow_public
            ),
        )
        machine = machine or self.one
        await self.repos.set_remotes(machine.agent_id, {REPO: settings})
        await self.repos.idle()

    async def point(self, remote: str, *, push: bool = True) -> None:
        """A save of the operator during a git command: nobody waits for it."""
        settings = MachineRepoSettings.model_construct(
            way="origin",
            remote=RemoteSettings.model_construct(
                url=self.host.url(remote), push=push, allow_public=False
            ),
        )
        await self.repos.set_remotes(self.one.agent_id, {REPO: settings})

    async def refs(self, folder: Path | None = None) -> dict[str, str]:
        """The refs of the store, or of ``folder``."""
        done = await asyncio.to_thread(
            run,
            folder or self.repos.origins.repo(self.key()),
            {"PATH": os.environ["PATH"]},
            "git",
            "for-each-ref",
            "--format=%(refname) %(objectname)",
        )
        return dict(line.split(" ") for line in done.ok().splitlines())

    async def github(self, branch: str = "main", name: str = REPO) -> str | None:
        return (await self.refs(self.host.repo(name))).get(f"refs/heads/{branch}")

    async def person(
        self,
        commit: str,
        branch: str = "main",
        *,
        base: str | None = None,
        name: str = REPO,
    ) -> str:
        """A person commits to GitHub in another way."""
        path = self.root / f"person-{len(list(self.root.glob('person-*')))}"
        env = self.one.env
        source = str(self.host.repo(name))
        await asyncio.to_thread(
            run, self.root, env, "git", "clone", "-q", source, str(path)
        )
        for args in (
            ("checkout", "-q", "-B", branch, *(() if base is None else (base,))),
            ("commit", "-q", "--allow-empty", "-m", commit),
            ("push", "-q", "--force", "origin", branch),
        ):
            (await asyncio.to_thread(run, path, env, "git", *args)).ok()
        return (
            await asyncio.to_thread(run, path, env, "git", "rev-parse", "HEAD")
        ).ok()

    async def view(self) -> dict[str, Any]:
        return (await self.repos.view(self.one.agent_id))[0]

    def revision(self) -> Revision:
        return self.repos.pusher.revision(self.key())

    def fresh(self) -> None:
        """The last fetch stays new, however slow the test is."""
        last = self.repos.origins._last
        for key, (_at, url, fault) in last.items():
            last[key] = (math.inf, url, fault)

    def stale(self) -> None:
        """The last fetch is old."""
        self.repos.origins._last.clear()


@asynccontextmanager
async def _port(sock: Path) -> AsyncIterator[int]:
    """The proxy device of a machine: from a TCP port to the socket."""

    async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError):
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        writer.close()

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        up_reader, up_writer = await asyncio.open_unix_connection(str(sock))
        await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()


@pytest.fixture
def fake_git(monkeypatch: pytest.MonkeyPatch) -> FakeGit:
    """No git process starts. Name it before ``world``: ``door`` looks at it then."""
    git = FakeGit()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", git.spawn)
    return git


@pytest.fixture
def door(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Each git command of the app that changes a ref of a store or starts a push runs
    inside ``RemotePusher.holding``, with the write gate and the ref lock."""
    inside: list[str] = []
    wrong: list[str] = []
    holding, spawn = RemotePusher.holding, asyncio.create_subprocess_exec

    @asynccontextmanager
    async def held(
        self: RemotePusher, key: str, revision: Revision, *checked: Any
    ) -> AsyncIterator[None]:
        async with holding(self, key, revision, *checked):
            assert self._service.lock(key).locked()
            assert GIT_WRITES.active
            inside.append(str(self._service.git(key).git_dir))
            try:
                yield
            finally:
                inside.pop()

    async def checked(*command: Any, **options: Any) -> Any:
        words = [str(c) for c in command]
        store = next((w for w in words if w.endswith("/mirror.git")), "")
        store = store.removeprefix("--git-dir=")
        writes = (
            "update-ref" in words
            or "push" in words
            or ("fetch" in words and "--dry-run" not in words)
            or ("receive-pack" in words and "--http-backend-info-refs" not in words)
        )
        if store and writes and store not in inside:
            wrong.append(" ".join(words))
        return await spawn(*command, **options)

    monkeypatch.setattr(RemotePusher, "holding", held)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", checked)
    yield
    assert wrong == []


@pytest.fixture
async def world(tmp_path: Path, door: None) -> AsyncIterator[World]:
    db = await Database.open(tmp_path / "hagent.db")
    data = tmp_path / "data"
    box: list[World] = []

    async def secret_for(_url: str) -> PushSecret | None:
        return box[0].secret

    @asynccontextmanager
    async def connect(agent_id: str) -> AsyncIterator[Reader]:
        yield LocalReader(tmp_path / agent_id)

    async def facts(_agent_id: str) -> dict[str, Any]:
        return {}

    async def agent_on(_agent_id: str) -> bool:
        return True

    async def proxy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        box[0].proxied.append((await reader.readline()).decode())
        writer.close()

    trap = await asyncio.start_server(proxy, "127.0.0.1", 0)
    trap_port = trap.sockets[0].getsockname()[1]
    async with (
        git_host(tmp_path / "github") as host,
        short_dir() as sockets,
        contextlib.AsyncExitStack() as stack,
    ):
        gate = RunGate()
        repos = MachineRepos(
            db,
            Mirror(data),
            connect,
            secret_for=lambda: secret_for,
            push_options=PushOptions(config=(f"http.sslCAInfo={host.ca}",)),
            resting=lambda: gate.closed,
        )
        server = ChannelServer(
            facts, ChannelServices(repos=repos, gate=gate, agent_on=agent_on)
        )
        found = World(db, repos, host, tmp_path, data, gate, server)
        box.append(found)
        for name in ("One", "Two"):
            data_of = AgentDefinition.from_json(
                json.dumps(definition(kind="machine", name=name))
            )
            agent = await db.run(partial(store.create_agent, definition=data_of))
            sock = sockets / f"{name}.sock"
            await server.open(agent.id, sock, None)
            port = await stack.enter_async_context(_port(sock))
            root = tmp_path / agent.id
            root.mkdir()
            await repos.set_remotes(agent.id, {})
            found.machines.append(
                Machine(agent.id, root, port, variables(port, trap_port))
            )
        try:
            yield found
            assert found.proxied == []
        finally:
            await server.close_all()
            await repos.stop()
            trap.close()
            await db.close()


async def register(world: World, machine: Machine | None = None, **body: Any) -> Any:
    view, _new = await world.repos.register((machine or world.one).agent_id, REPO, body)
    await world.repos.idle()
    return view


async def ready(world: World, *, private: bool = True) -> None:
    """A repository on GitHub with ``main``, and a clone of it in the machine."""
    world.host.add(private=private)
    await world.person("first")
    await register(world)
    await world.set(allow_public=not private)
    await world.one.clone()


# ------------------------------------------------------------ fetch


@pytest.mark.parametrize("private", [True, False])
async def test_a_fetch_shows_each_branch_of_github(world: World, private: bool) -> None:
    world.host.add(private=private)
    if not private:
        # Also with no GitHub connection.
        world.secret = None
    main = await world.person("first")
    topic = await world.person("topic", "topic/a")
    await register(world)
    await world.set()
    await world.one.clone()
    assert await world.one.remote_branches() == {"main": main, "topic/a": topic}
    # A change on GitHub is there at the next git command. A deleted branch goes, and a
    # new branch can use its place.
    new = await world.person("second")
    bare = world.host.repo()
    await asyncio.to_thread(
        run, bare, world.one.env, "git", "update-ref", "-d", "refs/heads/topic/a"
    )
    topic = await world.person("again", "topic")
    world.stale()
    (await world.one.git("fetch", "-q", "--prune", "origin")).ok()
    assert await world.one.remote_branches() == {"main": new, "topic": topic}
    (await world.one.git("merge", "-q", "origin/main")).ok()
    assert (await world.one.git("rev-parse", "main")).ok() == new
    view = (await world.view())["origin"]
    assert (view["branches"], view["error"], view["skipped"]) == (2, None, 0)
    # The readers of ``main`` know it.
    assert (await world.view())["mirror"]["commit"] == new


async def test_the_names_of_the_programs_are_hidden(world: World) -> None:
    await ready(world)
    await world.person("fake", "program/x/change")
    world.stale()
    (await world.one.git("fetch", "-q", "origin")).ok()
    assert set(await world.one.remote_branches()) == {"main"}
    assert (await world.view())["origin"]["skipped"] == 1
    done = await world.one.git("push", "origin", "main:program/x/change")
    done.refused("the names below program/ are for the connected programs")
    # No ref of the app is there for the agent.
    listed = (await world.one.git("ls-remote", "origin")).ok()
    assert "refs/hagent" not in listed


async def test_a_fetch_when_github_is_down(world: World) -> None:
    await ready(world)
    world.host.down = True
    world.stale()
    done = await world.one.git("fetch", "origin")
    done.refused("hagent cannot reach the remote; nothing changed")
    assert str(world.host.port) not in done.err
    assert "remote_unreachable" in (await world.view())["origin"]["error"]
    # An error holds for some seconds, so git does not wait again.
    world.fresh()
    count = world.host.fetches()
    (await world.one.git("fetch", "origin")).refused("cannot reach")
    assert world.host.fetches() == count
    world.host.down = False
    world.stale()
    (await world.one.git("fetch", "origin")).ok()
    assert (await world.view())["origin"]["error"] is None


async def test_no_access_and_a_redirect(world: World) -> None:
    world.host.add()
    await world.person("first")
    await register(world)
    world.secret = None
    await world.set()
    done = await world.one.git("ls-remote", world.one.url, at=world.one.root)
    done.refused("the remote refuses the access of hagent")
    # A redirect must not get the token.
    world.secret = PushSecret("token", TOKEN)
    world.host.redirect = f"https://127.0.0.1:{world.host.port}/example/elsewhere"
    world.stale()
    world.host.seen.clear()
    done = await world.one.git("ls-remote", world.one.url, at=world.one.root)
    done.refused("the remote has a new address")
    assert not any("elsewhere" in path for _m, path, _p in world.host.seen)


async def test_the_idle_fetch_backs_off(world: World) -> None:
    await ready(world)
    new = await world.person("second")
    # The last fetch is new enough.
    world.fresh()
    await world.repos.poll()
    await world.repos.idle()
    assert (await world.refs())["refs/heads/main"] != new
    world.stale()
    await world.repos.poll()
    await world.repos.idle()
    assert (await world.refs())["refs/heads/main"] == new
    world.host.down = True
    world.stale()
    await world.repos.poll()
    await world.repos.idle()
    count = len(world.host.seen)
    world.stale()
    await world.repos.poll()
    await world.repos.idle()
    assert len(world.host.seen) == count
    # The button does not wait.
    world.host.down = False
    await world.repos.sync_now(world.one.agent_id, REPO)
    await world.repos.idle()
    assert (await world.view())["origin"]["error"] is None


# ------------------------------------------------------------ push


async def test_a_push_reaches_github(world: World) -> None:
    await ready(world)
    commit = await world.one.commit("mine")
    done = await world.one.git("push", "origin", "main")
    done.ok()
    assert "main -> main" in done.err
    assert await world.github() == commit
    assert (await world.refs())["refs/heads/main"] == commit
    view = await world.view()
    assert view["push"]["pushed"] == commit
    assert view["mirror"]["commit"] == commit
    # With nothing new, git sends nothing.
    count = world.host.pushes()
    (await world.one.git("push", "origin", "main")).ok()
    assert world.host.pushes() == count


async def test_a_push_after_a_change_on_github(world: World) -> None:
    await ready(world)
    theirs = await world.person("theirs")
    await world.one.commit("mine")
    before = await world.refs()
    world.stale()
    done = await world.one.git("push", "origin", "main")
    done.refused(
        "! [rejected]        main -> main (fetch first)",
        "Updates were rejected because the remote contains work that you do not",
    )
    assert await world.github() == theirs
    assert (await world.refs())["refs/heads/main"] in {
        theirs,
        before["refs/heads/main"],
    }
    # The usual way out works.
    (await world.one.git("fetch", "-q", "origin")).ok()
    (await world.one.git("merge", "-q", "-m", "merge", "origin/main")).ok()
    (await world.one.git("push", "origin", "main")).ok()
    assert await world.github() == (await world.one.git("rev-parse", "main")).ok()


async def test_github_moves_during_a_push(world: World) -> None:
    await ready(world)
    await world.one.commit("mine")
    theirs: list[str] = []

    async def move() -> None:
        if not theirs:
            theirs.append(await world.person("theirs"))

    world.host.before_push = move
    done = await world.one.git("push", "origin", "main")
    done.refused("rejected] ", "main -> main (fetch first)")
    assert await world.github() == theirs[0]
    refs = await world.refs()
    assert refs["refs/heads/main"] == theirs[0]
    assert not any(ref.startswith(STAGE) for ref in refs)


async def test_no_force_and_no_delete_of_main(world: World) -> None:
    await ready(world)
    main = await world.one.commit("mine")
    (await world.one.git("push", "-q", "origin", "main")).ok()
    (await world.one.git("commit", "-q", "--amend", "-m", "other")).ok()
    count = world.host.pushes()
    lease = f"--force-with-lease=main:{main}"
    for args in (("--force", "origin", "main"), (lease, "origin", "main")):
        (await world.one.git("push", *args)).refused("(non-fast-forward)")
    (await world.one.git("push", "origin", "+main")).refused("(non-fast-forward)")
    for args in (("--delete", "origin", "main"), ("--force", "origin", ":main")):
        (await world.one.git("push", *args)).refused("hagent never deletes main")
    for name in ("Main", "HEAD", "main/x"):
        done = await world.one.git(
            "push", "--force", "origin", f"main:refs/heads/{name}"
        )
        assert done.code != 0
    (await world.one.git("push", "origin", "main:refs/tags/v1")).refused()
    assert world.host.pushes() == count
    assert await world.github() == main
    assert (await world.refs())["refs/heads/main"] == main


async def test_raw_commands_cannot_move_main_back(world: World) -> None:
    """A client that is not git."""
    await ready(world)
    first = await world.github()
    main = await world.one.commit("mine")
    (await world.one.git("push", "-q", "origin", "main")).ok()

    async def raw(old: str, new: str, ref: str) -> str:
        line = f"{old} {new} {ref}\0report-status".encode()
        empty = (
            b""
            if new == ZERO
            else b"PACK\0\0\0\2\0\0\0\0"
            + bytes.fromhex("029d08823bd8a8eab510ad6ac75c823cfd3ed31e")
        )
        async with (
            aiohttp.ClientSession() as session,
            session.post(
                f"{world.one.url}/{RECEIVE}",
                data=packet(line) + b"0000" + empty,
                headers={"Content-Type": f"application/x-{RECEIVE}-request"},
            ) as response,
        ):
            return (await response.read()).decode()

    assert first is not None
    assert "non-fast-forward" in await raw(main, first, "refs/heads/main")
    assert "fetch first" in await raw(first, first, "refs/heads/main")
    assert "never deletes main" in await raw(main, ZERO, "refs/heads/main")
    for ref in ("refs/hagent/agent/x", "refs/hagent/push/main", "refs/heads/../x"):
        assert "ok " + ref not in await raw(ZERO, first, ref)
    # A push of the commit that is there gives no right on the branch.
    topic = await world.person("theirs", "topic")
    world.stale()
    (await world.one.git("fetch", "-q", "origin")).ok()
    await raw(topic, topic, "refs/heads/topic")
    assert MARK + "topic" not in await world.refs()
    assert await world.github() == main


async def test_the_own_branches(world: World) -> None:
    """Force and delete work on a branch while the last commit is of the agent."""
    await ready(world)
    git = world.one.git
    (await git("checkout", "-q", "-b", "fix")).ok()
    await world.one.commit("one")
    (await git("push", "-q", "origin", "fix")).ok()
    (await git("commit", "-q", "--amend", "-m", "better")).ok()
    better = (await git("rev-parse", "HEAD")).ok()
    (await git("push", "origin", "fix")).refused("(non-fast-forward)")
    assert await world.github("fix") != better
    (await git("push", "--force", "origin", "fix")).ok()
    assert await world.github("fix") == better
    # A person adds a commit: the branch is not only of the agent now.
    theirs = await world.person("theirs", "fix", base=better)
    world.stale()
    (await git("fetch", "-q", "origin")).ok()
    (await git("push", "--force", "origin", "fix")).refused("(non-fast-forward)")
    (await git("push", "origin", ":fix")).refused("hagent deletes only your branches")
    assert await world.github("fix") == theirs
    (await git("merge", "-q", "origin/fix")).ok()
    await world.one.commit("two")
    (await git("push", "-q", "origin", "fix")).ok()
    (await git("push", "-q", "origin", ":fix")).ok()
    assert await world.github("fix") is None
    refs = await world.refs()
    assert not {"refs/heads/fix", MARK + "fix"} & refs.keys()


async def test_a_force_loses_no_new_commit(world: World) -> None:
    """GitHub moved an own branch during a forced push."""
    await ready(world)
    (await world.one.git("checkout", "-q", "-b", "fix")).ok()
    old = await world.one.commit("one")
    (await world.one.git("push", "-q", "origin", "fix")).ok()
    (await world.one.git("commit", "-q", "--amend", "-m", "better")).ok()
    theirs: list[str] = []

    async def move() -> None:
        if not theirs:
            theirs.append(await world.person("theirs", "fix", base=old))

    world.host.before_push = move
    done = await world.one.git("push", "--force", "origin", "fix")
    done.refused("(fetch first)")
    assert await world.github("fix") == theirs[0]


@pytest.mark.parametrize("cut", ["before", "after"])
@pytest.mark.parametrize("branch", ["main", "fix"])
async def test_the_connection_to_github_ends_in_a_push(
    world: World, cut: str, branch: str
) -> None:
    await ready(world)
    if branch == "fix":
        (await world.one.git("checkout", "-q", "-b", "fix")).ok()
    before = await world.github(branch)
    commit = await world.one.commit("mine")
    world.host.cut_push = cut
    done = await world.one.git("push", "origin", branch)
    refs = await world.refs()
    if cut == "after":
        # GitHub has it, so the push worked.
        done.ok()
        assert await world.github(branch) == commit
        assert refs[MARK + branch] == commit
    else:
        done.refused("hagent cannot reach the remote; nothing changed")
        assert await world.github(branch) == before
    assert refs.get(f"refs/heads/{branch}") == await world.github(branch)
    assert not any(ref.startswith(STAGE) for ref in refs)
    world.host.cut_push = None
    (await world.one.git("push", "origin", branch)).ok()
    assert await world.github(branch) == commit


@pytest.mark.parametrize("cut", ["before", "after"])
async def test_github_goes_away_in_a_push(world: World, cut: str) -> None:
    """The app cannot ask GitHub how the push ended, so it says so."""
    await ready(world)
    old = await world.github()
    commit = await world.one.commit("mine")
    world.host.cut_push = cut

    async def down() -> None:
        world.host.down = True

    world.host.before_push = down
    done = await world.one.git("push", "origin", "main")
    done.refused("the result is not known; run git fetch origin")
    assert (await world.refs())["refs/heads/main"] == old
    assert "remote_unreachable" in (await world.view())["origin"]["push_error"]
    world.host.down, world.host.cut_push = False, None
    world.stale()
    (await world.one.git("fetch", "-q", "origin")).ok()
    assert (await world.one.remote_branches())["main"] == (
        commit if cut == "after" else old
    )


async def test_the_app_stops_after_github_took_the_push(world: World) -> None:
    await ready(world)
    old = await world.github()
    commit = await world.one.commit("mine")
    there, never = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        there.set()
        await never.wait()

    world.host.after_push = hold
    push = asyncio.create_task(world.one.git("push", "origin", "main"))
    await there.wait()
    assert await world.github() == commit
    # The stop of the app.
    await asyncio.wait_for(world.server.close(world.one.agent_id), 20)
    assert (await push).code != 0
    refs = await world.refs()
    assert refs["refs/heads/main"] == old
    # The next start: a new service on the same disk.
    world.host.after_push = _nothing
    never.set()
    repos = MachineRepos(
        world.db,
        Mirror(world.data),
        world.repos._connect,
        secret_for=world.repos._secret_for,
        push_options=PushOptions(config=(f"http.sslCAInfo={world.host.ca}",)),
    )
    # Before the app knows the definition, it touches nothing.
    await repos.sweep()
    await repos.poll()
    await repos.idle()
    assert await world.refs() == refs
    first, world.repos = world.repos, repos
    await first.stop()
    await world.set()
    refs = await world.refs()
    assert refs["refs/heads/main"] == commit
    # It knows that the agent made this commit, and it leaves no stage.
    assert refs[MARK + "main"] == commit
    assert not any(ref.startswith(STAGE) for ref in refs)
    assert repos.mirror.state(world.one.agent_id, REPO).commit == commit
    await repos.stop()


async def _nothing() -> None:
    return None


async def test_two_pushes_at_the_same_time(world: World) -> None:
    await ready(world)
    other = world.one.root / "other"
    (
        await world.one.git("clone", "-q", world.one.url, str(other), at=world.one.root)
    ).ok()
    mine = await world.one.commit("mine")
    (await world.one.git("commit", "-q", "--allow-empty", "-m", "yours", at=other)).ok()
    yours = (await world.one.git("rev-parse", "HEAD", at=other)).ok()
    done = await asyncio.gather(
        world.one.git("push", "origin", "main"),
        world.one.git("push", "origin", "main", at=other),
    )
    assert sorted(d.code == 0 for d in done) == [False, True]
    loser = next(d for d in done if d.code)
    loser.refused("fetch first")
    winner = mine if done[0].code == 0 else yours
    assert await world.github() == winner
    assert (await world.refs())["refs/heads/main"] == winner


async def test_github_refuses_a_push(world: World) -> None:
    """A protected branch."""
    await ready(world)
    hook = world.host.repo() / "hooks" / "update"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho protected-by-a-rule >&2\nexit 1\n")
    hook.chmod(0o755)
    old = await world.github()
    await world.one.commit("mine")
    done = await world.one.git("push", "origin", "main")
    done.refused("the remote refused the push of hagent")
    assert "protected-by-a-rule" not in done.err
    assert (await world.refs())["refs/heads/main"] == old
    assert "push_refused" in (await world.view())["origin"]["push_error"]
    hook.unlink()
    (await world.one.git("push", "origin", "main")).ok()
    assert (await world.view())["origin"]["push_error"] is None


async def test_the_switches_of_the_operator(world: World) -> None:
    await ready(world, private=False)
    await world.one.commit("mine")
    old = await world.github()
    count = world.host.pushes()
    await world.set(push=False)
    (await world.one.git("push", "origin", "main")).refused(
        "the operator turned the push to the remote off"
    )
    await world.set(allow_public=False)
    (await world.one.git("push", "origin", "main")).refused("the remote is public")
    assert (await world.github(), world.host.pushes()) == (old, count)
    assert (await world.refs())["refs/heads/main"] == old
    await world.set(allow_public=True)
    (await world.one.git("push", "origin", "main")).ok()


# ------------------------------------------------------------ the first contact


async def test_no_remote(world: World) -> None:
    """hagent keeps ``main``. A later remote gets it, and the own branches."""
    view = await register(world)
    assert (view["way"], view["path"]) == ("origin", None)
    assert view["origin"] == f"http://127.0.0.1:3180/git/{REPO}.git"
    await world.one.start()
    main = (await world.one.git("rev-parse", "HEAD")).ok()
    (
        await world.one.git(
            "push",
            "-q",
            "origin",
            "main",
        )
    ).ok()
    (await world.one.git("push", "-q", "origin", "main:fix")).ok()
    (await world.one.git("commit", "-q", "--amend", "-m", "other")).ok()
    (await world.one.git("push", "--force", "origin", "main")).refused(
        "(non-fast-forward)"
    )
    copy = world.one.root / "copy"
    (
        await world.one.git("clone", "-q", world.one.url, str(copy), at=world.one.root)
    ).ok()
    assert (await world.one.git("rev-parse", "HEAD", at=copy)).ok() == main
    assert world.host.seen == []
    assert (await world.view())["mirror"]["commit"] == main
    world.host.add()
    # The operator must choose the origin: only a remote is no choice.
    await world.set(way="copy")
    (await world.one.git("fetch", "origin")).refused("the automatic copy")
    await world.set()
    assert (await world.github(), await world.github("fix")) == (main, main)


async def test_another_history_waits_for_the_operator(world: World) -> None:
    await register(world)
    await world.one.start()
    ours = (await world.one.git("rev-parse", "HEAD")).ok()
    (await world.one.git("push", "-q", "origin", "main")).ok()
    world.host.add()
    theirs = await world.person("first")
    agent_id = world.one.agent_id
    # The page asks before the change.
    await world.set(way="copy")
    found = await world.repos.compare_origin(agent_id, REPO)
    url = world.host.url()
    assert found == {"history": "other", "url": url, "store": ours, "remote": theirs}
    # A change with no answer moves nothing.
    await world.set()
    (await world.one.git("fetch", "origin")).refused(
        "the operator must confirm it first"
    )
    assert (await world.refs())["refs/heads/main"] == ours
    assert await world.github() == theirs
    view = (await world.view())["origin"]
    assert (view["other_history"], view["other_store"]) == (theirs, ours)
    # An answer for another remote or commit does not count.
    for answer in (
        (world.host.url("other"), theirs, ours),
        (url, ours, ours),
        (url, theirs, theirs),
    ):
        with pytest.raises(RepoError, match="changed after the check"):
            await world.repos.accept_origin(agent_id, REPO, *answer)
    await world.repos.accept_origin(agent_id, REPO, url, theirs, ours)
    await world.repos.idle()
    refs = await world.refs()
    assert refs["refs/heads/main"] == theirs
    assert refs[REPLACED + "main"] == ours
    view = (await world.view())["origin"]
    assert (view["other_history"], view["replaced"]) == (None, ours)
    assert await world.github() == theirs


async def test_the_management_routes(world: World) -> None:
    await register(world)
    await world.one.start()
    (await world.one.git("push", "-q", "origin", "main")).ok()
    world.host.add()
    theirs = await world.person("first")
    await world.set()
    http = HttpServer(host="127.0.0.1", port=0)
    parts = AgentReader(world.db), world.repos
    http.add_routes(RepoApi(lambda: parts).routes())
    base = f"/api/agents/{world.one.agent_id}/machine/repos/{REPO}/origin"
    async with TestClient(TestServer(http.make_app())) as client:
        found = await client.post(f"{base}/check")
        data = await found.json()
        assert (found.status, data["history"]) == (200, "other")
        url, ours = world.host.url(), data["store"]
        for body, status in (
            ({"url": url}, 400),
            ([], 400),
            ({"url": url, "commit": theirs}, 400),
            ({"url": url, "commit": ZERO, "store": ours}, 409),
            ({"url": url, "commit": theirs, "store": ZERO}, 409),
            ({"url": url, "commit": theirs, "store": ours}, 200),
        ):
            assert (await client.post(f"{base}/accept", json=body)).status == status
        await world.repos.idle()
        assert (await world.refs())["refs/heads/main"] == theirs
        other = base.replace(f"/{REPO}/", "/other/")
        assert (await client.post(f"{other}/check")).status == 404
        world.host.down = True
        found = await client.post(f"{base}/check")
        assert found.status == 502
        text = await found.text()
        assert "remote_unreachable" in text
        assert TOKEN not in text


async def test_an_answer_before_the_change(world: World) -> None:
    """The answer waits for the change, but it counts only for the two commits that the
    operator saw."""
    await register(world)
    await world.one.start()
    (await world.one.git("push", "-q", "origin", "main")).ok()
    world.host.add()
    await world.person("first")
    agent_id = world.one.agent_id
    await world.set(way="copy")

    async def answer() -> dict[str, Any]:
        found = await world.repos.compare_origin(agent_id, REPO)
        await world.repos.accept_origin(
            agent_id, REPO, found["url"], found["remote"], found["store"]
        )
        return found

    ours = (await answer())["store"]
    await world.repos.poll()
    await world.repos.idle()
    # GitHub goes on after the answer, so the app asks again.
    newer = await world.person("second")
    await world.set()
    assert (await world.refs())["refs/heads/main"] == ours
    assert (await world.view())["origin"]["other_history"] == newer
    await world.set(way="copy")
    await answer()
    await world.set()
    assert (await world.refs())["refs/heads/main"] == newer


async def test_the_answer_needs_what_the_operator_saw(world: World) -> None:
    """While the dialog is open, the copy or a person can add a commit."""
    await register(world)
    await world.one.start()
    (await world.one.git("push", "origin", "main")).ok()
    world.host.add()
    await world.person("distinct")
    await world.set(way="copy", push=False)
    agent_id = world.one.agent_id
    found = await world.repos.compare_origin(agent_id, REPO)
    assert found["history"] == "other"
    path = world.repos.origins.repo(world.key())
    new = await world.one.commit("later")
    (await world.one.git("push", str(path), "main")).ok()
    assert new != found["store"]
    with pytest.raises(RepoError, match="changed after the check"):
        await world.repos.accept_origin(
            agent_id, REPO, found["url"], found["remote"], found["store"]
        )
    # The app looks at the remote again, not at its last fetch.
    found = await world.repos.compare_origin(agent_id, REPO)
    await world.person("newer")
    with pytest.raises(RepoError, match="changed after the check"):
        await world.repos.accept_origin(
            agent_id, REPO, found["url"], found["remote"], found["store"]
        )
    await world.set(push=False)
    assert (await world.refs())["refs/heads/main"] == new


async def test_no_branch_goes_out_before_the_answer(world: World) -> None:
    await register(world)
    await world.one.start()
    for ref in ("main", "main:topic"):
        (await world.one.git("push", "origin", ref)).ok()
    ours = (await world.one.git("rev-parse", "HEAD")).ok()
    world.host.add()
    theirs = await world.person("distinct")
    count = world.host.pushes()
    await world.set()
    assert (await world.view())["origin"]["other_history"] == theirs
    assert (await world.github("topic"), world.host.pushes()) == (None, count)
    await world.repos.accept_origin(
        world.one.agent_id, REPO, world.host.url(), theirs, ours
    )
    await world.repos.idle()
    assert (await world.github(), await world.github("topic")) == (theirs, ours)


async def test_a_refused_branch_stays(world: World) -> None:
    """The remote takes one branch of two. The other one waits in the store."""
    await register(world)
    await world.one.start()
    for ref in ("main", "main:good", "main:topic"):
        (await world.one.git("push", "origin", ref)).ok()
    main = (await world.one.git("rev-parse", "HEAD")).ok()
    world.host.add()
    hook = world.host.repo() / "hooks" / "update"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text('#!/bin/sh\n[ "$1" != refs/heads/topic ]\n')
    hook.chmod(0o755)
    await world.set()
    assert await world.github("topic") is None
    assert (await world.github(), await world.github("good")) == (main, main)
    refs = await world.refs()
    assert refs["refs/heads/topic"] == refs[MARK + "topic"] == main
    assert (await world.view())["origin"]["error"].startswith("push_refused")
    assert world.repos.origins.state(world.key()).contact != world.host.url()
    (await world.one.git("fetch", "origin")).refused("the remote refused the push")
    hook.unlink()
    world.stale()
    (await world.one.git("fetch", "origin")).ok()
    assert await world.github("topic") == main
    assert (await world.view())["origin"]["error"] is None


# ------------------------------------------------------------ changes during a push


async def test_the_remote_becomes_public(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app looks before each push. No result is a refusal."""
    await ready(world)
    await world.one.commit("first push")
    (await world.one.git("push", "origin", "main")).ok()
    old = await world.github()

    async def broken(*_args: Any, **_kwargs: Any) -> bool:
        raise GitError("down")

    await world.one.commit("second push")
    with monkeypatch.context() as patch:
        patch.setattr(Git, "ls_remote", broken)
        (await world.one.git("push", "origin", "main")).refused(
            "cannot tell if the remote is public"
        )
    world.host.private.clear()
    (await world.one.git("push", "origin", "main")).refused("the remote is public")
    assert await world.github() == old
    assert (await world.refs())["refs/heads/main"] == old


async def test_the_remote_changes_before_the_push(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await ready(world)
    world.host.add("next")
    origins = world.repos.origins
    take = origins._take

    async def change(*args: Any) -> str | None:
        found = await take(*args)
        await world.point("next")
        return found

    monkeypatch.setattr(origins, "_take", change)
    await world.one.commit("pending")
    (await world.one.git("push", "origin", "main:topic")).refused(
        "the operator changed the remote"
    )
    await world.repos.idle()
    for name in (REPO, "next"):
        assert await world.github("topic", name) is None
    assert "refs/heads/topic" not in await world.refs()


async def test_the_push_goes_off_before_the_push(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await ready(world)
    await world.one.commit("pending")
    secret = world.repos.pusher._secret

    async def off(key: str) -> Any:
        await world.point(REPO, push=False)
        return await cast("Any", secret(key))

    monkeypatch.setattr(world.repos.pusher, "_secret", off)
    (await world.one.git("push", "origin", "main:topic")).refused(
        "the operator changed the remote"
    )
    assert await world.github("topic") is None


async def test_the_remote_changes_after_the_push(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The old remote has the commit. The state of the new one does not say so."""
    await ready(world)
    base = await world.github()
    world.host.add("next")
    push = Git.push
    moved = False

    async def change(self: Git, *args: Any, **kwargs: Any) -> None:
        nonlocal moved
        await push(self, *args, **kwargs)
        if not moved:
            moved = True
            await world.point("next")

    monkeypatch.setattr(Git, "push", change)
    commit = await world.one.commit("pending")
    (await world.one.git("push", "origin", "main")).refused("the old remote took")
    await world.repos.idle()
    assert await world.github() == commit
    # The first contact sent ``main`` of the store.
    assert await world.github("main", "next") == base
    assert (await world.refs())["refs/heads/main"] == base
    assert (await world.view())["push"]["pushed"] != commit


@pytest.mark.parametrize("wait", ["body", "lock"])
async def test_the_remote_changes_during_the_upload(
    world: World, monkeypatch: pytest.MonkeyPatch, wait: str
) -> None:
    """The remote of the start of the request counts, not the one after the wait for
    the body or for the lock of the repository."""
    await ready(world)
    world.host.add("next")
    body = GitHttp.body
    tasks: list[asyncio.Task[None]] = []

    @asynccontextmanager
    async def upload(self: GitHttp, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        async with body(self, *args, **kwargs) as found:
            if wait == "body":
                await world.point("next")
            else:
                lock = world.repos._sync_lock(world.key())
                await lock.acquire()

                async def queued() -> None:
                    # The request waits for the lock now.
                    await wait_until(lambda: bool(lock._waiters), HANG_SECONDS)
                    await world.point("next")
                    lock.release()

                tasks.append(asyncio.create_task(queued()))
            yield found

    monkeypatch.setattr(GitHttp, "body", upload)
    await world.one.commit("pending")
    (await world.one.git("push", "origin", "main:topic")).refused(
        "the operator changed the remote"
    )
    await asyncio.gather(*tasks)
    await world.repos.idle()
    for name in (REPO, "next"):
        assert await world.github("topic", name) is None


async def test_the_remote_changes_during_an_export(world: World) -> None:
    """GitHub took the push, and the move of the store waits for the export."""
    await ready(world)
    base = await world.github()
    world.host.add("next")
    commit = await world.one.commit("pending")

    async def pause() -> None:
        world.host.after_push = nothing
        await GIT_WRITES.pause(HANG_SECONDS)

    async def nothing() -> None:
        pass

    world.host.after_push = pause
    push = asyncio.create_task(world.one.git("push", "origin", "main"))
    try:
        await wait_until(lambda: bool(GIT_WRITES._open), HANG_SECONDS)
        assert await world.github() == commit
        # The change does not wait for the export.
        await world.point("next")
    finally:
        GIT_WRITES.resume()
    (await push).refused("the old remote took")
    await world.repos.idle()
    assert await world.github("main", "next") == base
    assert (await world.refs())["refs/heads/main"] == base


@pytest.mark.parametrize("way", ["origin", "copy"])
@pytest.mark.parametrize("when", ["during", "after"])
async def test_the_remote_becomes_public_during_an_export(
    world: World, monkeypatch: pytest.MonkeyPatch, way: str, when: str
) -> None:
    """A push that waited for an export asks again if the remote is public. The export
    starts during the public check, or after it."""
    world.host.add()
    await world.one.start()
    await register(world, path="/work")
    await world.set(way=way)
    if way == "origin":
        (await world.one.git("push", "origin", "main")).ok()
    base = await world.github()
    assert base is not None
    await world.one.commit("pending")
    pusher = world.repos.pusher
    owner: Any = Git if when == "during" else pusher
    name = "ls_remote" if when == "during" else "_checked"
    original = getattr(owner, name)
    paused = asyncio.Event()

    async def step(*args: Any, **kwargs: Any) -> Any:
        if when == "during" and not paused.is_set():
            await GIT_WRITES.pause(HANG_SECONDS)
            paused.set()
        found = await original(*args, **kwargs)
        if when == "after" and not paused.is_set():
            await GIT_WRITES.pause(HANG_SECONDS)
            paused.set()
        return found

    monkeypatch.setattr(owner, name, step)
    if way == "origin":
        push = asyncio.create_task(world.one.git("push", "origin", "main"))
    else:
        await world.repos.poll()
    try:
        await asyncio.wait_for(paused.wait(), HANG_SECONDS)
        # The push waits for the end of the export.
        await wait_until(lambda: bool(GIT_WRITES._open), HANG_SECONDS)
        world.host.private.clear()
    finally:
        GIT_WRITES.resume()
    if way == "origin":
        (await push).refused("public")
    await world.repos.idle()
    assert await world.github() == base


async def test_a_copy_sends_the_commit_that_it_reports(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``main`` moves between the start of a push and git."""
    world.host.add()
    await world.one.start()
    await register(world, path="/work")
    await world.set(way="copy")
    second = await world.one.commit("second")
    pusher = world.repos.pusher
    check, save = pusher._checked, pusher._save
    entered, go = asyncio.Event(), asyncio.Event()
    found: list[tuple[str | None, str | None]] = []

    async def block(*args: Any) -> Any:
        entered.set()
        await go.wait()
        return await check(*args)

    async def record(folder: Path, state: Any) -> None:
        found.append((state.pushed, await world.github()))
        await save(folder, state)

    monkeypatch.setattr(pusher, "_checked", block)
    monkeypatch.setattr(pusher, "_save", record)
    await world.repos.poll()
    await asyncio.wait_for(entered.wait(), HANG_SECONDS)
    third = await world.one.commit("third")
    await world.repos.poll()
    await asyncio.gather(*world.repos._tasks.values())
    assert (await world.refs())["refs/heads/main"] == third
    go.set()
    await world.repos.idle()
    # The next push sends the rest.
    assert found == [(second, second), (third, third)]


async def _staged_only(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A push of ``release`` that ends between the stage and GitHub, because the
    operator changes the remote to ``next``."""
    origins = world.repos.origins
    take = origins._take

    async def change(*args: Any) -> Any:
        found = await take(*args)
        assert found is None
        assert STAGE + "release" in await world.refs()
        await world.point("next")
        return found

    with monkeypatch.context() as patch:
        patch.setattr(origins, "_take", change)
        push = await world.one.git("push", "origin", "main:release")
    push.refused("the operator changed the remote")


@pytest.mark.parametrize("back", [False, True])
async def test_a_stage_gives_no_right_on_a_branch(
    world: World, monkeypatch: pytest.MonkeyPatch, back: bool
) -> None:
    """A person has the same branch at the same commit, on the new remote or on the
    old one after the change back. No remote got the push of the agent."""
    await ready(world)
    main = await world.github()
    assert main is not None
    host = world.host.add("next")
    (await world.one.git("push", "-q", str(host), "main")).ok()
    name = REPO if back else "next"
    if not back:
        (await world.one.git("push", "-q", str(host), "main:release")).ok()
    with monkeypatch.context() as patch:
        if back:
            # The app does not see the other remote at all.
            patch.setattr(world.repos, "nudge", lambda *_: None)
        await _staged_only(world, patch)
        if back:
            await world.person("theirs", "release", base=main)
            (
                await world.one.git(
                    "push", "-qf", str(world.host.repo()), "main:release"
                )
            ).ok()
            await world.point(REPO)
    await world.repos.idle()
    world.stale()
    (await world.one.git("fetch", "origin")).ok()
    refs = await world.refs()
    assert MARK + "release" not in refs
    assert not any(ref.startswith(STAGE) for ref in refs)
    (await world.one.git("push", "origin", ":release")).refused(
        "hagent deletes only your branches"
    )
    assert await world.github("release", name) == main


async def test_the_marks_are_for_one_remote(world: World) -> None:
    """The agent owns a branch only on the remote that got it from the agent."""
    await ready(world)
    git = world.one.git
    for branch in ("both", "mine"):
        (await git("push", "origin", f"main:{branch}")).ok()
    main = await world.github()
    # A person has ``both`` on the next remote, at the same commit.
    host = world.host.add("next")
    (await git("push", "-q", str(host), "main", "main:both")).ok()
    await world.set(remote="next")
    refs = await world.refs()
    assert (refs.get(MARK + "both"), refs.get(MARK + "mine")) == (None, main)
    assert await world.github("mine", "next") == main
    (await git("push", "origin", ":both")).refused("hagent deletes only your branches")
    (await git("push", "origin", ":mine")).ok()


async def test_a_question_keeps_the_marks(world: World) -> None:
    """A change to a remote with another history, and back before the answer."""
    await ready(world)
    (await world.one.git("push", "origin", "main:mine")).ok()
    world.host.add("next")
    await world.person("distinct", name="next")
    await world.set(remote="next")
    assert (await world.view())["origin"]["other_history"] is not None
    await world.set()
    origin = (await world.view())["origin"]
    assert (origin["other_history"], origin["error"]) == (None, None)
    (await world.one.git("push", "origin", ":mine")).ok()


@pytest.mark.parametrize("end", ["refused", "stop"])
async def test_the_marks_of_a_first_contact_that_did_not_end(
    world: World, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    """The next contact knows which branches the remote got from the app."""
    await ready(world)
    for branch in ("bad", "good"):
        (await world.one.git("push", "origin", f"main:{branch}")).ok()
    main = await world.github()
    host = world.host.add("next")
    (await world.one.git("push", "-q", str(host), "main")).ok()
    with monkeypatch.context() as patch:
        if end == "stop":

            async def stop(*_args: Any) -> None:
                raise asyncio.CancelledError

            patch.setattr(world.repos.origins, "_show", stop)
        else:
            hook = host / "hooks" / "update"
            hook.parent.mkdir(exist_ok=True)
            hook.write_text('#!/bin/sh\ntest "$1" != refs/heads/bad\n')
            hook.chmod(0o755)
        await world.set(remote="next")
    assert await world.github("good", "next") == main
    if end == "refused":
        assert (await world.view())["origin"]["error"].startswith("push_refused")
        (host / "hooks" / "update").unlink()
        # A person makes the refused branch.
        (await world.one.git("push", "-q", str(host), "main:bad")).ok()
    await world.repos.sync_now(world.one.agent_id, REPO)
    await world.repos.idle()
    assert (await world.view())["origin"]["error"] is None
    refs = await world.refs()
    assert refs.get(MARK + "good") == main
    assert refs.get(MARK + "bad") == (main if end == "stop" else None)


async def test_a_change_does_not_wait_for_the_network(world: World) -> None:
    await ready(world)
    base = await world.github()
    world.host.add("next")
    commit = await world.one.commit("pending")
    there, go = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        there.set()
        await go.wait()

    world.host.before_push = hold
    push = asyncio.create_task(world.one.git("push", "origin", "main"))
    await there.wait()
    async with asyncio.timeout(HANG_SECONDS):
        await world.point("next")
    go.set()
    (await push).refused("the old remote took")
    await world.repos.idle()
    assert (await world.github(), await world.github("main", "next")) == (commit, base)


type _Site = tuple[tuple[str, int], ...]


def _site(waits: Any) -> _Site:
    """The place in the app where a coroutine waits: each frame down to the await."""
    frames: list[tuple[str, int]] = []
    while waits is not None:
        for kind in ("cr", "ag", "gi"):
            frame = getattr(waits, f"{kind}_frame", None)
            if frame is not None:
                if "hagent_app" in frame.f_code.co_filename:
                    frames.append((Path(frame.f_code.co_filename).name, frame.f_lineno))
                waits = getattr(
                    waits, "gi_yieldfrom" if kind == "gi" else f"{kind}_await"
                )
                break
        else:
            # A step of an async generator does not name its generator.
            waits = next(
                (r for r in gc.get_referents(waits) if isinstance(r, _WAITS)), None
            )
    return tuple(frames)


_WAITS = (types.CoroutineType, types.AsyncGeneratorType, types.GeneratorType)


@types.coroutine
def _driven(
    coro: Coroutine[Any, Any, Any], at: Callable[[_Site], None]
) -> Generator[Any, Any, Any]:
    """Run ``coro`` and call ``at`` each time that it waits."""
    step = partial(coro.send, None)
    while True:
        try:
            future = step()
        except StopIteration as end:
            return end.value
        at(_site(coro))
        try:
            step = partial(coro.send, (yield future))
        except BaseException as err:
            step = partial(coro.throw, err)


@dataclass
class Changes:
    """The operator changes the remote to ``name`` when the app waits at ``target``."""

    world: World
    name: str
    branches: Callable[[], dict[str, str]]
    target: _Site | None = None
    sites: dict[_Site, None] = field(default_factory=dict)
    task: asyncio.Task[None] | None = None
    # The branches of the store at the change. The new remote can get only these.
    heads: dict[str, str] | None = None
    # A push request started after the change.
    late: bool = False

    def at(self, site: _Site) -> None:
        self.sites.setdefault(site)
        if site == self.target:
            self.start()

    def start(self) -> asyncio.Task[None]:
        if self.task is None:
            self.task = asyncio.create_task(self._change())
        return self.task

    async def _change(self) -> None:
        await self.world.point(self.name)
        # No other task runs between the change and this read.
        self.heads = self.branches()

    def drive(self, patch: pytest.MonkeyPatch, owner: Any, name: str) -> None:
        original = getattr(owner, name)

        async def driven(*args: Any, **kwargs: Any) -> Any:
            if name == "answer" and args[-1].path.endswith(RECEIVE):
                self.late = self.heads is not None
            return await _driven(original(*args, **kwargs), self.at)

        patch.setattr(owner, name, driven)


# A new remote with no branch, and one with another history.
NEXT = ("empty", "distinct")
COMMANDS = ("main", "topic", "fetch", "timer")
EMPTY_PACK = b"PACK\0\0\0\2\0\0\0\0" + bytes.fromhex(
    "029d08823bd8a8eab510ad6ac75c823cfd3ed31e"
)


class RealGit:
    """The commands of a machine and the state of all repositories, with git."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.commit = ""

    async def prepare(self, command: str) -> None:
        world = self.world
        await ready(world)
        for name in NEXT:
            world.host.add(name)
        await world.person("distinct", name=NEXT[1])
        self.commit = await world.one.commit("pending")
        if command in {"fetch", "timer"}:
            await world.person("new")
            await world.person("branch", "fix")

    def folders(self) -> list[Path]:
        host = self.world.host
        return [
            self.world.repos.origins.folder(self.world.key()),
            self.world.one.work,
            *(host.repo(name) for name in (REPO, *NEXT)),
        ]

    def save(self) -> None:
        for n, folder in enumerate(self.folders()):
            shutil.copytree(folder, self.world.root / "saved" / str(n))

    def load(self) -> None:
        for n, folder in enumerate(self.folders()):
            shutil.rmtree(folder)
            shutil.copytree(self.world.root / "saved" / str(n), folder)

    def heads(self, name: str | None = None) -> dict[str, str]:
        """The branches of the store, or of a remote."""
        world = self.world
        done = run(
            world.repos.origins.repo(world.key())
            if name is None
            else world.host.repo(name),
            {"PATH": os.environ["PATH"]},
            *("git", "for-each-ref", "--format=%(refname) %(objectname)", HEADS),
        )
        return dict(line.split(" ") for line in done.ok().splitlines())

    async def fetch(self) -> None:
        await self.world.one.git("fetch", "origin")

    async def push(self, branch: str) -> bool:
        done = await self.world.one.git("push", "origin", f"main:{branch}")
        return done.code == 0


class MemoryGit(RealGit):
    """The same with ``FakeGit`` and the two requests of each git command."""

    def __init__(self, world: World, git: FakeGit) -> None:
        super().__init__(world)
        self.git = git
        self.saved: Any = None

    async def prepare(self, command: str) -> None:
        git, url = self.git, self.world.host.url
        first = git.commit("first")
        git.remotes = {
            url(REPO): {HEADS + "main": first},
            url(NEXT[0]): {},
            url(NEXT[1]): {HEADS + "main": git.commit("distinct")},
        }
        await register(self.world)
        await self.world.set()
        self.commit = git.commit("pending", first)
        if command in {"fetch", "timer"}:
            git.remotes[url(REPO)] = {
                HEADS + "main": git.commit("new", first),
                HEADS + "fix": git.commit("branch", first),
            }

    def folders(self) -> list[Path]:
        # The state files of the app.
        return super().folders()[:1]

    def save(self) -> None:
        super().save()
        self.saved = self.git.save()

    def load(self) -> None:
        super().load()
        self.git.load(self.saved)

    def heads(self, name: str | None = None) -> dict[str, str]:
        world = self.world
        refs = (
            self.git.stores[world.repos.origins.repo(world.key())].refs
            if name is None
            else self.git.remotes[world.host.url(name)]
        )
        return {ref: c for ref, c in refs.items() if ref.startswith(HEADS)}

    async def fetch(self) -> None:
        async with aiohttp.ClientSession(headers={"Git-Protocol": "version=2"}) as http:
            await self._ask(http, UPLOAD, b"0000")

    async def push(self, branch: str) -> bool:
        ref = HEADS + branch
        async with aiohttp.ClientSession() as http:

            def command(refs: str) -> bytes:
                found = [
                    line.split(" ")[0][-40:]
                    for line in refs.splitlines()
                    if line.endswith(" " + ref)
                ]
                line = f"{(found or [ZERO])[0]} {self.commit} {ref}\0report-status"
                return packet(line.encode()) + b"0000" + EMPTY_PACK

            return f"ok {ref}" in await self._ask(http, RECEIVE, command)

    async def _ask(
        self,
        http: aiohttp.ClientSession,
        service: str,
        body: bytes | Callable[[str], bytes],
    ) -> str:
        """What git does: read the refs, and then send the request."""
        url = self.world.one.url
        async with http.get(f"{url}/info/refs?service={service}") as answer:
            refs = await answer.text()
            if answer.status != 200:
                return refs
        async with http.post(
            f"{url}/{service}",
            data=body if isinstance(body, bytes) else body(refs),
            headers={"Content-Type": f"application/x-{service}-request"},
        ) as answer:
            return await answer.text()


async def _at_a_wait(
    git: RealGit,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    name: str,
    target: _Site | None = None,
) -> Changes:
    """Run ``command`` and change the remote to ``name`` at ``target``. The new remote
    gets only what the store had at this time, and nothing when it has another
    history."""
    world = git.world
    with monkeypatch.context() as patch:
        # Back to the first remote, with no fetch.
        patch.setattr(world.repos, "nudge", lambda *_: None)
        patch.setattr(world.repos.pusher, "nudge", lambda *_: None)
        await world.point(REPO)
    git.load()
    theirs = git.heads(name)
    world.stale()
    change = Changes(world, name, git.heads, target)
    with monkeypatch.context() as patch:
        change.drive(patch, GitHttp, "answer")
        change.drive(patch, MachineRepos, "_sync_origin")
        # These run in a task of their own.
        change.drive(patch, GitStore, "receive")
        change.drive(patch, GitStore, "_move")
        done = False
        if command == "timer":
            await world.repos.poll()
            await world.repos.idle()
        elif command == "fetch":
            await git.fetch()
        else:
            done = await git.push(command)
        if target is None:
            # The command works when nothing changes.
            assert git.heads() == git.heads(REPO)
            assert done or command in {"fetch", "timer"}
            return change
        await change.start()
        await world.repos.idle()
    assert change.heads is not None
    found, store = git.heads(name), git.heads()
    if done:
        # Only a push that the store has is a success.
        assert store[HEADS + command] == git.commit, target
    if name == NEXT[1]:
        assert (found, store) == (theirs, change.heads), target
    else:
        allowed = set(change.heads.values()) | ({git.commit} if change.late else set())
        assert set(found.values()) <= allowed, target
    return change


@pytest.mark.parametrize("command", COMMANDS)
async def test_the_remote_changes_at_each_place(
    fake_git: FakeGit, world: World, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """One change for each line of the app that waits in a push or in a fetch, also for
    a line that waits for another function."""
    git = MemoryGit(world, fake_git)
    await git.prepare(command)
    git.save()
    seen: set[tuple[str, int]] = set()
    places = []
    for site in (await _at_a_wait(git, monkeypatch, command, NEXT[0])).sites:
        if not seen.issuperset(site):
            places.append(site)
        seen.update(site)
    assert len(places) > 10, places
    for site in places:
        for name in NEXT:
            await _at_a_wait(git, monkeypatch, command, name, site)


# About 30 minutes of CPU time: run it after a change of the locks or of the revision.
PARTS = 8


@pytest.mark.skipif(
    os.environ.get("HAGENT_ORIGIN_FULL") != "1",
    reason="HAGENT_ORIGIN_FULL=1 runs each wait with the real git",
)
@pytest.mark.parametrize("part", range(PARTS))
@pytest.mark.parametrize("command", COMMANDS)
async def test_the_remote_changes_at_each_wait(
    world: World, monkeypatch: pytest.MonkeyPatch, command: str, part: int
) -> None:
    """One change for each way to each wait, with git. The two kinds of a new remote
    take turns, and the other push or fetch has them the other way round."""
    git = RealGit(world)
    await git.prepare(command)
    git.save()
    sites = list((await _at_a_wait(git, monkeypatch, command, NEXT[0])).sites)
    assert len(sites) > 20, sites
    turn = command in {"topic", "timer"}
    for n, site in list(enumerate(sites))[part::PARTS]:
        await _at_a_wait(git, monkeypatch, command, NEXT[(n + turn) % 2], site)


async def test_a_branch_below_main(world: World) -> None:
    """git keeps no ``main/topic`` beside ``main``. With no ``main`` on the remote, the
    app keeps its own one and hides the other."""
    await register(world)
    await world.one.start()
    (await world.one.git("push", "origin", "main")).ok()
    main = (await world.one.git("rev-parse", "HEAD")).ok()
    world.host.add()
    await world.person("branch", "main/topic")
    fix = await world.person("fix", "fix")
    count = world.host.pushes()
    for push in (False, True):
        await world.set(push=push)
        view = (await world.view())["origin"]
        assert view["error"] is None
        assert (view["no_main"], view["beside_main"], view["skipped"]) == (True, 1, 1)
        (await world.one.git("fetch", "origin")).ok()
        assert await world.one.remote_branches() == {"main": main, "fix": fix}
        await world.repos.sync_now(world.one.agent_id, REPO)
        await world.repos.idle()
        assert (await world.view())["origin"]["error"] is None
    # The app does not try what git refuses.
    assert world.host.pushes() == count
    # A person makes the place free.
    await asyncio.to_thread(
        run,
        world.host.repo(),
        world.one.env,
        *("git", "update-ref", "-d", "refs/heads/main/topic"),
    )
    await world.repos.sync_now(world.one.agent_id, REPO)
    await world.repos.idle()
    assert await world.github() == main
    view = (await world.view())["origin"]
    assert (view["no_main"], view["beside_main"]) == (False, 0)


async def test_a_stop_after_a_new_history(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page shows the old commit also when the app stopped before the state."""
    await ready(world)
    base = await world.github()
    old = await world.person("old")
    world.stale()
    origins = world.repos.origins
    await origins.refresh(world.key(), world.revision())
    await world.person("rewrite", base=base)
    world.stale()

    async def stop(*_args: Any) -> None:
        raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        patch.setattr(origins, "_save", stop)
        with pytest.raises(asyncio.CancelledError):
            await origins.refresh(world.key(), world.revision())
    await origins.refresh(world.key(), world.revision())
    assert (await world.refs())[REPLACED + "main"] == old
    view = (await world.view())["origin"]
    assert view["replaced"] == old
    assert view["replaced_at"] is not None


async def test_a_long_name(world: World) -> None:
    """git compares the name in the answer with the one that it sent."""
    await ready(world)
    name = "x" * 200
    commit = await world.one.commit("second")
    (await world.one.git("push", "origin", f"main:{name}")).ok()
    assert await world.github(name) == commit


async def test_the_first_contact_sends_newer_commits(world: World) -> None:
    await ready(world)
    await world.set(remote=None)
    commit = await world.one.commit("mine")
    (await world.one.git("push", "-q", "origin", "main")).ok()
    # With the push off, GitHub would replace the commits.
    await world.set(way="copy", push=False)
    found = await world.repos.compare_origin(world.one.agent_id, REPO)
    assert found["history"] == "other"
    await world.set()
    assert await world.github() == commit


async def test_github_changes_its_history(world: World) -> None:
    """After the first contact, GitHub decides. The old commit stays."""
    await ready(world)
    old = await world.one.commit("mine")
    (await world.one.git("push", "-q", "origin", "main")).ok()
    new = await world.person("rewritten", base=f"{old}~1")
    world.stale()
    (await world.one.git("fetch", "-q", "origin")).ok()
    refs = await world.refs()
    assert (refs["refs/heads/main"], refs[REPLACED + "main"]) == (new, old)
    assert (await world.view())["origin"]["replaced"] == old
    # A fetch of the operator does not put back what GitHub dropped.
    (await world.one.git("push", "-q", "origin", "main:fix")).ok()
    bare, env = world.host.repo(), world.one.env
    await asyncio.to_thread(run, bare, env, "git", "update-ref", "-d", "refs/heads/fix")
    await world.repos.sync_now(world.one.agent_id, REPO)
    await world.repos.idle()
    assert (await world.github(), await world.github("fix")) == (new, None)
    # GitHub loses ``main``: the readers keep the last one, and the button sends it.
    await asyncio.to_thread(
        run, bare, env, "git", "update-ref", "-d", "refs/heads/main"
    )
    world.stale()
    (await world.one.git("fetch", "-q", "origin")).ok()
    assert (await world.refs())["refs/heads/main"] == new
    assert (await world.view())["origin"]["no_main"]
    await world.repos.sync_now(world.one.agent_id, REPO)
    await world.repos.idle()
    assert await world.github() == new
    assert not (await world.view())["origin"]["no_main"]


# ------------------------------------------------------------ who can do what


async def test_the_token_is_nowhere(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """In no output of git, no file of the machine, no log, no view and no state."""
    caplog.set_level(logging.DEBUG)
    await ready(world)
    await world.one.commit("mine")
    (await world.one.git("push", "origin", "main")).ok()
    trace = {"GIT_CURL_VERBOSE": "1", "GIT_TRACE": "1", "GIT_TRACE_PACKET": "1"}

    async def traced(*args: str) -> str:
        done = await asyncio.to_thread(
            run, world.one.work, world.one.env | trace, "git", *args
        )
        return done.out + done.err

    texts = [await traced("fetch", "origin")]
    world.host.down = True
    world.stale()
    texts += [await traced("fetch", "origin"), await traced("push", "origin", "main:x")]
    # GitHub sends the token back in an error.
    world.host.down = False
    hook = world.host.repo() / "hooks" / "update"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\necho {TOKEN} >&2\nexit 1\n")
    hook.chmod(0o755)
    world.stale()
    texts.append(await traced("push", "origin", "main:x"))
    assert "refused the push" in texts[-1]
    # GitHub did get it.
    assert TOKEN in {password for _m, _p, password in world.host.seen}
    texts += world.one.outputs
    texts.append(caplog.text)
    texts.append(json.dumps(await world.view()))
    texts.append(json.dumps(await world.repos.channel_list(world.one.agent_id)))
    for text in texts:
        assert TOKEN not in text
    # The address of the remote is only for the operator.
    for text in (*texts[:4], *world.one.outputs):
        assert str(world.host.port) not in text.replace(str(world.one.port), "")
    for folder in (world.data, *(m.root for m in world.machines)):
        for path in folder.rglob("*"):
            if path.is_file():
                assert TOKEN.encode() not in path.read_bytes(), path


async def test_a_machine_reaches_only_its_own_repositories(world: World) -> None:
    await ready(world)
    one, two = world.machines
    done = await two.git("ls-remote", two.url, at=two.root)
    done.refused("not found")
    # The same name is another repository.
    await register(world, two)
    await two.start()
    (await two.git("push", "-q", "origin", "main")).ok()
    assert await world.github() != (await two.git("rev-parse", "HEAD")).ok()
    base = f"http://127.0.0.1:{two.port}/git"
    names = (
        f"../{one.agent_id}/{REPO}",
        f"%2e%2e%2f{one.agent_id}%2f{REPO}",
        f"{one.agent_id}/{REPO}",
        f"{one.agent_id}%2f{REPO}",
        "%2e%2e",
        ".work",
    )
    async with aiohttp.ClientSession() as session:
        for name in names:
            url = f"{base}/{name}.git/info/refs?service=git-upload-pack"
            async with session.get(URL(url, encoded=True)) as response:
                assert response.status in {400, 404}, name


async def test_a_machine_cannot_choose_the_remote(world: World) -> None:
    await ready(world)
    other = world.host.add("other")
    for body in (
        {"remote": {"url": world.host.url("other")}},
        {"way": "origin"},
        {"path": "/srv/work", "way": "origin"},
    ):
        with pytest.raises(RepoError, match="the body takes only"):
            await world.repos.register(world.one.agent_id, REPO, body)
    await world.one.commit("mine")
    (await world.one.git("push", "-q", "origin", "main")).ok()
    assert await world.refs(other) == {}
    assert not any("/other/" in path for _m, path, _p in world.host.seen)


async def test_the_copy_stays_until_the_operator_changes_it(world: World) -> None:
    """An agent of now: the app reads ``main``, and the origin is closed."""
    world.host.add()
    machine = world.one
    machine.work.mkdir()
    (await machine.git("init", "-q", "--initial-branch=main")).ok()
    first = await machine.commit("first")
    await register(world, path="/work")
    await world.set(way="copy")
    assert (await world.view())["way"] == "copy"
    assert (await world.view())["origin"] is None
    assert await world.github() == first
    (await machine.git("remote", "add", "origin", machine.url)).ok()
    for args in (("fetch", "origin"), ("push", "origin", "main")):
        (await machine.git(*args)).refused("hagent copies this repository")
    second = await machine.commit("second")
    await world.repos.poll()
    await world.repos.idle()
    assert await world.github() == second
    # The operator changes the way: the app reads the machine no more.
    await world.set()
    assert (await world.view())["way"] == "origin"
    third = await machine.commit("third")
    await world.repos.poll()
    await world.repos.idle()
    assert await world.github() == second
    (await machine.git("push", "origin", "main")).ok()
    assert await world.github() == third
    # And back.
    await world.set(way="copy")
    fourth = await machine.commit("fourth")
    await world.repos.poll()
    await world.repos.idle()
    assert await world.github() == fourth


async def test_only_the_operator_ends_a_copy(world: World) -> None:
    """Also when the agent registers the repository again with no path, and when the
    app starts."""
    machine = world.one
    machine.work.mkdir()
    (await machine.git("init", "-q", "--initial-branch=main")).ok()
    await machine.commit("first")
    await register(world, path="/work")
    view = await register(world)
    assert (view["way"], view["path"], view["origin"]) == ("copy", "/work", None)
    # The app starts: the copy does not wait for the definition.
    world.repos._origin_names.clear()
    commit = await machine.commit("second")
    await world.repos.poll()
    await world.repos.idle()
    assert (await world.refs())["refs/heads/main"] == commit
    done = await machine.git("ls-remote", machine.url)
    done.refused("the app is starting")


async def test_a_copy_needs_a_path(world: World) -> None:
    await ready(world)
    main = await world.github()
    await world.set(way="copy")
    view = await world.repos.channel_get(world.one.agent_id, REPO)
    assert view["error"].startswith("no_path: ")
    assert (await world.refs())["refs/heads/main"] == main


# ------------------------------------------------------------ export, maintenance, stop


async def test_an_export_pauses_the_writes(world: World) -> None:
    await ready(world)
    before = await world.refs()
    await world.one.commit("mine")
    await GIT_WRITES.pause(HANG_SECONDS)
    try:
        push = asyncio.create_task(world.one.git("push", "origin", "main"))
        await wait_until(lambda: bool(GIT_WRITES._open), HANG_SECONDS)
        assert not push.done()
        assert await world.refs() == before
        world.stale()
        await world.person("branch", "topic")
        await world.repos.poll()
        assert GIT_WRITES.active == 0
        assert await world.refs() == before
    finally:
        GIT_WRITES.resume()
    (await push).ok()
    await world.repos.idle()
    assert await world.github() == (await world.refs())["refs/heads/main"]


async def test_an_export_starts_during_a_push(world: World) -> None:
    """GitHub has the commit, and the store waits for the end of the export."""
    await ready(world)
    before = (await world.refs())["refs/heads/main"]
    commit = await world.one.commit("mine")

    async def pause() -> None:
        await GIT_WRITES.pause(HANG_SECONDS)

    world.host.after_push = pause
    push = asyncio.create_task(world.one.git("push", "origin", "main"))
    try:
        # The next write of the push waits for the export.
        await wait_until(lambda: bool(GIT_WRITES._open), HANG_SECONDS)
        assert await world.github() == commit
        assert (await world.refs())["refs/heads/main"] == before
    finally:
        GIT_WRITES.resume()
    (await push).ok()
    assert (await world.refs())["refs/heads/main"] == commit


async def test_the_maintenance_mode(world: World) -> None:
    await ready(world)
    await world.one.commit("mine")
    count = len(world.host.seen)
    world.gate.seal()
    world.stale()
    (await world.one.git("fetch", "origin")).refused("maintenance mode")
    (await world.one.git("push", "origin", "main")).refused("maintenance mode")
    await world.repos.poll()
    await world.repos.idle()
    assert len(world.host.seen) == count
    world.gate.open()
    (await world.one.git("push", "origin", "main")).ok()


async def test_the_maintenance_mode_waits_for_a_push(world: World) -> None:
    await ready(world)
    commit = await world.one.commit("mine")
    there, go = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        there.set()
        await go.wait()

    world.host.before_push = hold
    push = asyncio.create_task(world.one.git("push", "origin", "main"))
    await there.wait()
    world.gate.seal()
    drain = asyncio.create_task(world.gate.drain(HANG_SECONDS))
    done, _ = await asyncio.wait([drain], timeout=0.2)
    assert not done
    go.set()
    assert await drain == 0
    (await push).ok()
    assert (await world.refs())["refs/heads/main"] == commit


async def test_a_stop_moves_all_refs_or_none(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await ready(world)
    stores = world.repos.origins.store
    run_moves = stores._move
    started, go = asyncio.Event(), asyncio.Event()

    async def slow(repo: Path, steps: Any) -> None:
        # The move of the branches, not the one of the hidden refs before it.
        if any(" refs/heads/" in line for lines in steps for line in lines):
            started.set()
            await go.wait()
        await run_moves(repo, steps)

    monkeypatch.setattr(stores, "_move", slow)
    main = await world.person("second")
    topic = await world.person("topic", "topic")
    world.stale()
    fetch = asyncio.create_task(
        world.repos.origins.refresh(world.key(), world.revision())
    )
    await started.wait()
    fetch.cancel()
    await asyncio.sleep(0)
    assert not fetch.done()
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await fetch
    refs = await world.refs()
    assert (refs["refs/heads/main"], refs["refs/heads/topic"]) == (main, topic)


# ------------------------------------------------------------ limits


async def test_the_limits(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    await ready(world)
    origins = world.repos.origins
    old = await world.github()
    (world.one.work / "large").write_bytes(os.urandom(300_000))
    (await world.one.git("add", "large")).ok()
    (await world.one.git("commit", "-q", "-m", "large")).ok()
    size = sum(
        p.stat().st_size for p in origins.repo(world.key()).rglob("*") if p.is_file()
    )
    limits = origins.limits
    monkeypatch.setattr(origins, "limits", replace(limits, body_bytes=100_000))
    assert (await world.one.git("push", "origin", "main")).code != 0
    monkeypatch.setattr(origins, "limits", replace(limits, store_bytes=size + 100_000))
    (await world.one.git("push", "origin", "main")).refused("too much disk space")
    monkeypatch.setattr(origins, "limits", limits)
    monkeypatch.setattr(origin_module, "MAX_BRANCHES", 1)
    await world.person("topic", "topic")
    world.stale()
    (await world.one.git("fetch", "origin")).refused("above a limit of hagent")
    assert await world.github() == old
    monkeypatch.setattr(origin_module, "MAX_BRANCHES", 10)
    world.stale()
    (await world.one.git("push", "origin", "main")).ok()


async def test_many_packs_become_one(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await ready(world)
    monkeypatch.setattr(origin_module, "MAX_PACKS", 0)
    for name in ("a", "b"):
        commit = await world.one.commit(name)
        (await world.one.git("push", "-q", "origin", "main")).ok()
    world.stale()
    await world.repos.poll()
    await world.repos.idle()
    packs = world.repos.origins.repo(world.key()) / "objects" / "pack"
    assert len(list(packs.glob("*.pack"))) == 1
    assert (await world.refs())["refs/heads/main"] == commit
    (await world.one.git("fsck")).ok()


# ------------------------------------------------------------ the variables


@pytest.mark.parametrize("kind", ["login", "service"])
async def test_the_channel_needs_no_proxy(world: World, kind: str) -> None:
    """git with the real ``/hagent/run/env``, as a login shell and as a systemd
    service get it. The fixture checks that no request reached the egress proxy."""
    await ready(world)
    file = world.root / "env"
    file.write_text(world.one.variables)
    await world.one.commit("mine")
    script = (
        'test -n "$HTTP_PROXY" -a -n "$http_proxy" -a -n "$no_proxy" &&'
        " git fetch origin && git push origin main"
    )
    base = {"PATH": os.environ["PATH"], "HOME": str(world.one.root)}
    if kind == "login":
        profile = PROFILE.read_text().replace("/hagent/run/env", str(file))
        (world.one.root / ".bash_profile").write_text(profile)
        command = ["bash", "-lc", script]
    else:
        if not _user_services():
            pytest.skip("no systemd for this user")
        base = dict(os.environ)
        command = [
            *("systemd-run", "--user", "--quiet", "--wait", "--pipe", "--collect"),
            f"--property=EnvironmentFile=-{file}",
            f"--property=WorkingDirectory={world.one.work}",
            *("/bin/sh", "-c", script),
        ]
    done = await asyncio.to_thread(run, world.one.work, base, *command)
    done.ok()
    assert await world.github() == (await world.one.git("rev-parse", "HEAD")).ok()
    # The proof that the variables work: another host goes to the proxy.
    probe = "git ls-remote http://git.invalid/x.git"
    if kind == "login":
        await asyncio.to_thread(run, world.one.work, base, "bash", "-lc", probe)
        assert world.proxied
        assert "git.invalid" in world.proxied[0]
        world.proxied.clear()


def _user_services() -> bool:
    if shutil.which("systemd-run") is None:
        return False
    done = subprocess.run(
        ["systemctl", "--user", "is-system-running"],  # noqa: S607
        capture_output=True,
        check=False,
    )
    return done.stdout.strip() in {b"running", b"degraded"}
