"""TASK-299.1: hagent as the git origin of a machine repository.

Three tests use the real git, with the variables of a machine, a local folder for the
machine and ``helpers/git_host.py`` for GitHub. All others send the requests of git
themselves, and ``helpers/fake_git.py`` answers the git commands of the app.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import logging
import math
import os
import re
import shutil
import subprocess
import types
from collections.abc import AsyncIterator, Callable, Coroutine, Generator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any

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
from hagent_app.repos import store as store_module
from hagent_app.repos.push import PushOptions, Revision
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
# A new remote with no branch, and one with another history.
NEXT = ("empty", "distinct")
COMMANDS = ("main", "topic", "fetch", "timer")
EMPTY_PACK = b"PACK\0\0\0\2\0\0\0\0" + bytes.fromhex(
    "029d08823bd8a8eab510ad6ac75c823cfd3ed31e"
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
        *,
        remote: str | None = REPO,
        way: Any = "origin",
        push: bool = True,
        allow_public: bool = False,
        wait: bool = True,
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
        await self.repos.set_remotes(self.one.agent_id, {REPO: settings})
        if wait:
            await self.repos.idle()

    async def point(self, remote: str) -> None:
        """A save of the operator during a git command: nobody waits for it."""
        await self.set(remote=remote, wait=False)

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
        return await asyncio.to_thread(self.host.commit, commit, branch, base, name)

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
    """No git process of the app starts."""
    git = FakeGit()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", git.spawn)
    return git


@pytest.fixture
async def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[World]:
    spawn = asyncio.create_subprocess_exec

    async def unsynced(*command: Any, env: Any, **options: Any) -> Any:
        # As ``_no_disk_sync`` of ``conftest.py``, for the git of the app and of GitHub.
        return await spawn(*command, env=env | {"GIT_TEST_FSYNC": "0"}, **options)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", unsynced)
    # A loaded computer gives a process of a low priority almost no time.
    monkeypatch.setattr(store_module, "_NICE", ())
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
            (root / ".gitconfig").write_text(
                "[core]\nfsync = none\n[maintenance]\nauto = false\n"
            )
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


def _branches(refs: dict[str, str]) -> dict[str, str]:
    return {r.removeprefix(HEADS): c for r, c in refs.items() if r.startswith(HEADS)}


@dataclass
class Sim:
    """A world with no git: the two requests of each git command, and ``FakeGit``."""

    world: World
    git: FakeGit
    http: aiohttp.ClientSession

    async def ready(self) -> str:
        """The remote has ``main``, and the way is the origin."""
        first = self.git.commit("first")
        self.add(main=first)
        await register(self.world)
        await self.world.set()
        return first

    def add(self, name: str = REPO, /, **heads: str) -> dict[str, str]:
        """A remote. The answer is its refs, for a change by a person."""
        refs = {HEADS + b: c for b, c in heads.items()}
        self.git.remotes[self.world.host.url(name)] = refs
        return refs

    def person(self, branch: str, commit: str | None, name: str = REPO) -> None:
        """A person changes a branch of a remote. The last fetch is old then."""
        refs = self.git.remotes[self.world.host.url(name)]
        refs.pop(HEADS + branch, None)
        if commit is not None:
            refs[HEADS + branch] = commit
        self.world.stale()

    def github(self, name: str = REPO) -> dict[str, str]:
        return _branches(self.git.remotes[self.world.host.url(name)])

    def refs(self) -> dict[str, str]:
        return self.git.stores[self.world.repos.origins.repo(self.world.key())].refs

    def heads(self) -> dict[str, str]:
        return _branches(self.refs())

    async def origin(self) -> dict[str, Any]:
        found: dict[str, Any] = (await self.world.view())["origin"]
        return found

    async def sync(self) -> None:
        """The button of the operator."""
        await self.world.repos.sync_now(self.world.one.agent_id, REPO)
        await self.world.repos.idle()

    async def fetch(self) -> str:
        """Why not, or an empty text."""
        ok, text = await self._ask(UPLOAD, lambda _refs: b"0000")
        return "" if ok else text

    async def push(self, branch: str, new: str, old: str | None = None) -> str:
        """The answer: ``ok``, or why not. ``old``: not the commit that the app shows.
        A force is no part of the request, so the app cannot see it."""
        ref = branch if branch.startswith("refs/") else HEADS + branch

        def command(refs: str) -> bytes:
            shown = {
                line.partition(" ")[2]: line.partition(" ")[0][-40:]
                for line in refs.splitlines()
            }
            line = f"{old or shown.get(ref, ZERO)} {new} {ref}\0report-status"
            pack = b"" if new == ZERO else EMPTY_PACK
            return packet(line.encode()) + b"0000" + pack

        ok, text = await self._ask(RECEIVE, command)
        return "ok" if ok and f"ok {ref}\n" in text else text

    async def _ask(
        self, service: str, body: Callable[[str], bytes]
    ) -> tuple[bool, str]:
        url = self.world.one.url
        async with self.http.get(f"{url}/info/refs?service={service}") as answer:
            refs = await answer.text()
            if answer.status != 200:
                return False, refs
        async with self.http.post(
            f"{url}/{service}",
            data=body(refs),
            headers={"Content-Type": f"application/x-{service}-request"},
        ) as answer:
            return answer.status == 200, await answer.text()


@pytest.fixture
async def sim(fake_git: FakeGit, world: World) -> AsyncIterator[Sim]:
    async with aiohttp.ClientSession(headers={"Git-Protocol": "version=2"}) as http:
        yield Sim(world, fake_git, http)


# ------------------------------------------------------------ with the real git


async def ready(world: World) -> None:
    """A repository on GitHub with ``main``, and a clone of it in the machine."""
    template = world.root.parent / "origin-template"
    if not template.exists():
        # Once for each process of pytest: a copy is faster than git.
        host = GitHost(template, template)
        host.commit("first", name=host.add().name)
        source = str(host.repo())
        (await world.one.git("clone", "-q", source, "work", at=template)).ok()
    shutil.copytree(template / "example", world.host.root / "example")
    await register(world)
    await world.set()
    shutil.copytree(template / "work", world.one.work)
    (await world.one.git("remote", "set-url", "origin", world.one.url)).ok()


async def test_the_usual_work_with_git(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await ready(world)
    git = world.one.git
    topic = await world.person("topic", "topic/a")
    world.stale()
    (await git("fetch", "-q", "origin")).ok()
    assert (await world.one.remote_branches())["topic/a"] == topic
    commit = await world.one.commit("mine")
    assert "main -> main" in (await git("push", "origin", "main")).err
    assert await world.github() == (await world.refs())["refs/heads/main"] == commit
    # A person was faster. The usual way out works.
    await world.person("theirs")
    await world.one.commit("late")
    world.stale()
    (await git("push", "origin", "main")).refused(
        "! [rejected]        main -> main (fetch first)"
    )
    (await git("fetch", "-q", "origin")).ok()
    (await git("merge", "-q", "-m", "merge", "origin/main")).ok()
    (await git("push", "origin", "main")).ok()
    assert await world.github() == (await git("rev-parse", "main")).ok()
    # A branch of the agent.
    (await git("checkout", "-q", "-b", "fix")).ok()
    await world.one.commit("fix")
    (await git("push", "origin", "fix")).ok()
    (await git("commit", "-q", "--amend", "-m", "better")).ok()
    (await git("push", "origin", "fix")).refused("(non-fast-forward)")
    (await git("push", "--force", "origin", "fix")).ok()
    assert await world.github("fix") == (await git("rev-parse", "fix")).ok()
    (await git("push", "origin", ":fix")).ok()
    assert await world.github("fix") is None
    (await git("push", "--force", "origin", "HEAD~2:main")).refused(
        "(non-fast-forward)"
    )
    # The app makes one pack, and it loses nothing.
    monkeypatch.setattr(origin_module, "MAX_PACKS", 0)
    world.stale()
    await world.repos.poll()
    await world.repos.idle()
    packs = world.repos.origins.repo(world.key()) / "objects" / "pack"
    assert len(list(packs.glob("*.pack"))) == 1
    copy = world.one.root / "copy"
    (await git("clone", "-q", world.one.url, str(copy), at=world.one.root)).ok()
    (await git("fsck", "--full", at=copy)).ok()
    assert "refs/hagent" not in (await git("ls-remote", "origin")).ok()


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
    # A redirect does not get it.
    world.host.redirect = f"https://127.0.0.1:{world.host.port}/example/elsewhere"
    world.stale()
    texts.append(await traced("fetch", "origin"))
    assert "the remote has a new address" in texts[-1]
    assert not any("elsewhere" in path for _m, path, _p in world.host.seen)
    # GitHub did get it.
    assert TOKEN in {password for _m, _p, password in world.host.seen}
    texts += world.one.outputs
    texts.append(caplog.text)
    texts.append(json.dumps(await world.view()))
    texts.append(json.dumps(await world.repos.channel_list(world.one.agent_id)))
    for text in texts:
        assert TOKEN not in text
    # The address of the remote is only for the operator. Look for an address as git and
    # curl write it: the digits alone can stand in a time of the trace.
    address = re.compile(rf"(?:127\.0\.0\.1:|port ){world.host.port}\b")
    for text in (*texts[:5], *world.one.outputs):
        assert not address.search(text)
    for folder in (world.data, *(m.root for m in world.machines)):
        for path in folder.rglob("*"):
            if path.is_file():
                assert TOKEN.encode() not in path.read_bytes(), path


async def test_the_copy_stays_until_the_operator_changes_it(world: World) -> None:
    """An agent of now: the app reads ``main``, and no push changes it."""
    world.host.add()
    machine = world.one
    await machine.start()
    first = (await machine.git("rev-parse", "HEAD")).ok()
    await register(world, path="/work")
    await world.set(way="copy")
    assert await world.github() == first
    await machine.commit("unread")
    (await machine.git("push", "origin", "main")).refused("hagent copies main")
    (await machine.git("fetch", "origin")).ok()
    assert await machine.remote_branches() == {"main": first}
    # The agent registers it again with no path, and the app starts.
    view = await register(world)
    assert (view["way"], view["path"], view["origin"]) == ("copy", "/work", None)
    ways = dict(world.repos._origin_names)
    world.repos._origin_names.clear()
    second = await machine.commit("second")
    await world.repos.poll()
    await world.repos.idle()
    assert (await world.refs())["refs/heads/main"] == second
    (await machine.git("fetch", "origin")).refused("the app is starting")
    world.repos._origin_names.update(ways)
    # The operator changes the way: the app reads the machine no more.
    await world.set()
    third = await machine.commit("third")
    await world.repos.poll()
    await world.repos.idle()
    assert await world.github() == second
    (await machine.git("push", "origin", "main")).ok()
    assert await world.github() == third


# ------------------------------------------------------------ a push


async def test_what_a_push_can_change(sim: Sim) -> None:
    """The client is not always git, so only the app counts."""
    first = await sim.ready()
    new = partial(sim.git.commit)
    mine, other = new("mine", first), new("other", first)
    assert await sim.push("main", mine) == "ok"
    assert sim.github() == sim.heads() == {"main": mine}
    view = await sim.world.view()
    assert (view["push"]["pushed"], view["mirror"]["commit"]) == (mine, mine)
    count = sim.git.started.count("push")
    for branch, commit, old, text in (
        ("main", other, None, "non-fast-forward"),
        ("main", first, None, "non-fast-forward"),
        ("main", new("next", mine), first, "fetch first"),
        ("main", ZERO, None, "hagent never deletes main"),
        ("Main", other, None, "no branch with the name Main"),
        ("main/x", other, None, "the branch main exists"),
        ("program/x/change", other, None, "for the connected programs"),
        ("refs/tags/v1", other, None, "push a branch"),
        ("refs/hagent/agent/x", other, None, "push a branch"),
        ("../x", other, None, ""),
    ):
        answer = await sim.push(branch, commit, old)
        assert answer != "ok"
        assert text in answer
    assert sim.git.started.count("push") == count
    # Another branch is of the agent while its last commit is of the agent.
    better = new("better", first)
    for commit in (new("fix", first), better):
        assert await sim.push("fix", commit) == "ok"
    theirs = new("theirs", better)
    sim.person("fix", theirs)
    assert "non-fast-forward" in await sim.push("fix", other)
    assert "deletes only your branches" in await sim.push("fix", ZERO)
    # A push of the commit that is there gives no right.
    await sim.push("fix", theirs)
    assert MARK + "fix" not in sim.refs()
    for commit in (new("more", theirs), ZERO):
        assert await sim.push("fix", commit) == "ok"
    assert sim.github() == sim.heads() == {"main": mine}


@pytest.mark.parametrize("branch", ["main", "fix"])
async def test_github_moves_during_a_push(sim: Sim, branch: str) -> None:
    """Also a force of the agent loses no new commit."""
    first = await sim.ready()
    old = sim.git.commit("old", first)
    assert await sim.push(branch, old) == "ok"
    theirs = sim.git.commit("theirs", old)

    async def move() -> None:
        sim.person(branch, theirs)

    sim.git.before["push"] = move
    mine = sim.git.commit("mine", old if branch == "main" else first)
    assert "fetch first" in await sim.push(branch, mine)
    assert sim.github()[branch] == sim.heads()[branch] == theirs
    assert not any(ref.startswith(STAGE) for ref in sim.refs())


@pytest.mark.parametrize(
    ("fault", "down", "text"),
    [
        ("before", False, "cannot reach the remote; nothing changed"),
        ("after", False, "ok"),
        ("before", True, "the result is not known"),
        ("after", True, "the result is not known"),
        ("refuse", False, "the remote refused the push"),
        ("stop", False, ""),
    ],
)
async def test_the_end_of_a_push_is_not_sure(
    sim: Sim, fault: str, down: bool, text: str
) -> None:
    """The next fetch tells what GitHub has, and whose it is. ``stop``: the app stops
    after GitHub took the push."""
    first = await sim.ready()
    commit = sim.git.commit("mine", first)
    there = asyncio.Event()

    async def fall() -> None:
        sim.git.faults["fetch"] = "before"

    async def hold() -> None:
        there.set()
        await asyncio.Event().wait()

    if fault == "stop":
        sim.git.after["push"] = hold
    elif fault == "refuse":
        sim.git.refuse.add("main")
    else:
        sim.git.faults["push"] = fault
    if down:
        sim.git.before["push"] = fall
    push = asyncio.create_task(sim.push("main", commit))
    if fault == "stop":
        await there.wait()
        await sim.world.server.close(sim.world.one.agent_id)
        with pytest.raises(aiohttp.ClientError):
            await push
    else:
        assert text in await push
        assert ((await sim.origin())["push_error"] is None) == (text == "ok")
    if text != "ok":
        assert sim.heads() == {"main": first}
    sim.git.faults.clear()
    sim.world.stale()
    await sim.world.repos.origins.refresh(sim.world.key(), sim.world.revision())
    took = fault in {"after", "stop"}
    assert sim.heads() == sim.github() == {"main": commit if took else first}
    assert sim.refs().get(MARK + "main") == (commit if took else None)
    assert not any(ref.startswith(STAGE) for ref in sim.refs())


async def test_the_operator_closes_the_push(sim: Sim) -> None:
    """Directly before each push. No answer about a public remote is a refusal."""
    first = await sim.ready()
    commit, url = sim.git.commit("mine", first), sim.world.host.url()
    sim.git.public.add(url)
    assert "the remote is public" in await sim.push("main", commit)
    sim.git.public.clear()
    sim.git.faults["ls-remote"] = "before"
    assert "cannot tell if the remote is public" in await sim.push("main", commit)
    sim.git.faults.clear()
    sim.world.secret = None
    assert await sim.push("main", commit) != "ok"
    sim.world.secret = PushSecret("token", TOKEN)
    await sim.world.set(push=False)
    assert "turned the push to the remote off" in await sim.push("main", commit)
    assert "push" not in sim.git.started
    assert sim.github() == sim.heads() == {"main": first}
    sim.git.public.add(url)
    await sim.world.set(allow_public=True)
    assert await sim.push("main", commit) == "ok"


async def test_a_push_waits_for_an_export(sim: Sim) -> None:
    """The remote becomes public during the wait, so the app asks again after it."""
    first = await sim.ready()
    commit = sim.git.commit("mine", first)
    sim.git.after["ls-remote"] = partial(GIT_WRITES.pause, HANG_SECONDS)
    push = asyncio.create_task(sim.push("main", commit))
    try:
        await wait_until(lambda: bool(GIT_WRITES._open), HANG_SECONDS)
        sim.git.public.add(sim.world.host.url())
    finally:
        GIT_WRITES.resume()
    assert "the remote is public" in await push
    assert sim.github() == sim.heads() == {"main": first}


async def test_the_maintenance_mode_waits_for_a_push(sim: Sim) -> None:
    first = await sim.ready()
    commit = sim.git.commit("mine", first)
    there, go = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        there.set()
        await go.wait()

    sim.git.after["push"] = hold
    push = asyncio.create_task(sim.push("main", commit))
    await there.wait()
    sim.world.gate.seal()
    drain = asyncio.create_task(sim.world.gate.drain(HANG_SECONDS))
    assert "maintenance mode" in await sim.push("main", commit)
    assert "maintenance mode" in await sim.fetch()
    assert not drain.done()
    go.set()
    assert (await push, await drain) == ("ok", 0)
    count = sim.git.started.count("fetch")
    sim.world.stale()
    await sim.world.repos.poll()
    await sim.world.repos.idle()
    assert sim.git.started.count("fetch") == count


# ------------------------------------------------------------ the first contact


async def test_no_remote(sim: Sim) -> None:
    """hagent keeps ``main``. A later remote gets it, and the own branches."""
    world = sim.world
    assert (await register(world))["way"] == "origin"
    main = sim.git.commit("first")
    for branch in ("main", "fix"):
        assert await sim.push(branch, main) == "ok"
    assert "non-fast-forward" in await sim.push("main", sim.git.commit("other"))
    assert not {"push", "fetch"} & set(sim.git.started)
    sim.add()
    # Only the operator opens the origin.
    await world.set(way="copy", push=False)
    late = sim.git.commit("late", main)
    for branch in ("main", "fix"):
        assert "hagent copies main" in await sim.push(branch, late)
    await world.set()
    assert sim.github() == {"main": main, "fix": main}
    # The remote is behind. With the push off, it would replace the commits.
    await world.set(remote=None)
    newer = sim.git.commit("newer", main)
    assert await sim.push("main", newer) == "ok"
    await world.set(way="copy", push=False)
    found = await world.repos.compare_origin(world.one.agent_id, REPO)
    assert found["history"] == "other"
    await world.set()
    assert sim.github()["main"] == newer


async def test_another_history_waits_for_the_operator(sim: Sim) -> None:
    """The answer counts only for the remote and the two commits that the operator
    saw. Before it, no ref moves and the remote gets nothing."""
    world = sim.world
    await register(world)
    ours, theirs = sim.git.commit("ours"), sim.git.commit("theirs")
    for branch in ("main", "topic"):
        assert await sim.push(branch, ours) == "ok"
    sim.add(main=theirs)
    await world.set()
    assert "the operator must confirm it first" in await sim.fetch()
    http = HttpServer(host="127.0.0.1", port=0)
    parts = AgentReader(world.db), world.repos
    http.add_routes(RepoApi(lambda: parts).routes())
    base = f"/api/agents/{world.one.agent_id}/machine/repos/{REPO}/origin"
    url, newer = world.host.url(), sim.git.commit("newer", theirs)
    async with TestClient(TestServer(http.make_app())) as client:
        found = await (await client.post(f"{base}/check")).json()
        assert found["history"] == "other"
        assert (found["url"], found["store"], found["remote"]) == (url, ours, theirs)
        right = {"url": url, "commit": theirs, "store": ours}

        async def accept(body: Any) -> int:
            return (await client.post(f"{base}/accept", json=body)).status

        for body, status in (
            ([], 400),
            ({"url": url, "commit": theirs}, 400),
            (right | {"url": world.host.url("other")}, 409),
            (right | {"commit": ours}, 409),
            (right | {"store": theirs}, 409),
        ):
            assert await accept(body) == status
        # A person goes on while the dialog is open.
        sim.person("main", newer)
        assert await accept(right) == 409
        assert (await sim.origin())["other_history"] == newer
        assert sim.heads() == {"main": ours, "topic": ours}
        assert sim.github() == {"main": newer}
        assert "push" not in sim.git.started
        assert await accept(right | {"commit": newer}) == 200
    await world.repos.idle()
    assert sim.heads() == sim.github() == {"main": newer, "topic": ours}
    assert sim.refs()[REPLACED + "main"] == ours
    origin = await sim.origin()
    assert (origin["other_history"], origin["replaced"]) == (None, ours)


async def test_a_refused_branch_stays(sim: Sim) -> None:
    """The remote takes one branch of three. The contact does not end before it has
    all, and only the branches that it got from the app are of the agent."""
    await register(sim.world)
    main = sim.git.commit("first")
    for branch in ("main", "good", "bad", "late"):
        assert await sim.push(branch, main) == "ok"
    sim.add(main=main)
    sim.git.refuse = {"bad", "late"}
    await sim.world.set()
    assert sim.github().keys() == {"main", "good"}
    assert sim.heads().keys() == {"main", "good", "bad", "late"}
    assert (await sim.origin())["error"].startswith("push_refused")
    assert "the remote refused the push" in await sim.fetch()
    sim.git.refuse.clear()
    # A person makes one of them, at the same commit.
    sim.person("bad", main)
    assert not await sim.fetch()
    assert sim.github().keys() == {"main", "good", "bad", "late"}
    marks = {r.removeprefix(MARK) for r in sim.refs() if r.startswith(MARK)}
    assert marks == {"good", "late"}


async def test_the_marks_are_for_one_remote(sim: Sim) -> None:
    """A person has the same branches at the same commit on the next remote. The agent
    pushed one to the old remote, and another one only came to the stage."""
    main = await sim.ready()
    for branch in ("both", "mine"):
        assert await sim.push(branch, main) == "ok"
    sim.add("next", main=main, both=main, staged=main)
    sim.git.before["ls-remote"] = partial(sim.world.point, "next")
    assert "the operator changed the remote" in await sim.push("staged", main)
    assert STAGE + "staged" in sim.refs()
    await sim.world.repos.idle()
    assert not any(ref.startswith(STAGE) for ref in sim.refs())
    assert "staged" not in sim.github()
    for branch in ("both", "staged"):
        assert "deletes only your branches" in await sim.push(branch, ZERO)
    # The question about another history, and back before the answer.
    sim.add("distinct", main=sim.git.commit("distinct"))
    await sim.world.set(remote="distinct")
    assert (await sim.origin())["other_history"] is not None
    await sim.world.set(remote="next")
    origin = await sim.origin()
    assert (origin["other_history"], origin["error"]) == (None, None)
    assert await sim.push("mine", ZERO) == "ok"
    assert sim.github("next").keys() == {"main", "both", "staged"}


# ------------------------------------------------------------ a change of the remote


async def test_a_change_does_not_wait_for_the_network(sim: Sim) -> None:
    """The old remote has the commit. The store and the new remote do not get it."""
    first = await sim.ready()
    sim.add("next")
    commit = sim.git.commit("mine", first)
    # git ends only after the change.
    sim.git.after["push"] = partial(sim.world.point, "next")
    assert "the old remote took" in await sim.push("main", commit)
    await sim.world.repos.idle()
    assert sim.github() == {"main": commit}
    assert sim.heads() == sim.github("next") == {"main": first}
    assert (await sim.world.view())["push"]["pushed"] != commit


type _Site = tuple[tuple[str, int], ...]


def _site(waits: Any) -> _Site:
    """The place in the app where a coroutine waits: each frame down to the await."""
    frames: list[tuple[str, int]] = []
    while waits is not None:
        for kind in ("cr", "ag", "gi"):
            frame = getattr(waits, f"{kind}_frame", None)
            if frame is not None:
                if "hagent_app" in frame.f_code.co_filename:
                    name = frame.f_code.co_filename.rpartition("/")[2]
                    frames.append((name, frame.f_lineno))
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


async def _at_a_wait(
    sim: Sim,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    name: str,
    target: _Site | None = None,
) -> Changes:
    """Run ``command`` and change the remote to ``name`` at ``target``. The new remote
    gets only what the store had at this time, and nothing when it has another
    history."""
    world, commit = sim.world, sim.git.commit("pending", sim.git.commit("first"))
    theirs = sim.github(name)
    change = Changes(world, name, sim.heads, target)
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
            await sim.fetch()
        else:
            done = await sim.push(command, commit) == "ok"
        if target is None:
            # The command works when nothing changes.
            assert sim.heads() == sim.github()
            assert done or command in {"fetch", "timer"}
            return change
        await change.start()
        await world.repos.idle()
    assert change.heads is not None
    found, store = sim.github(name), sim.heads()
    if done:
        # Only a push that the store has is a success.
        assert store[command] == commit, target
    if name == NEXT[1]:
        assert (found, store) == (theirs, change.heads), target
    else:
        allowed = set(change.heads.values()) | ({commit} if change.late else set())
        assert set(found.values()) <= allowed, target
    return change


@pytest.mark.parametrize("name", NEXT)
@pytest.mark.parametrize("command", COMMANDS)
async def test_the_remote_changes_at_each_place(
    sim: Sim, monkeypatch: pytest.MonkeyPatch, command: str, name: str
) -> None:
    """One change for each line of the app that waits in a push or in a fetch, also for
    a line that waits for another function. ``HAGENT_ORIGIN_FULL=1``: for each way to
    each wait."""
    first = await sim.ready()
    sim.add(NEXT[0])
    sim.add(NEXT[1], main=sim.git.commit("distinct"))
    if command in {"fetch", "timer"}:
        sim.person("main", sim.git.commit("new", first))
        sim.person("fix", sim.git.commit("branch", first))
    folder = sim.world.repos.origins.folder(sim.world.key())
    saved = sim.git.save()
    shutil.copytree(folder, sim.world.root / "saved")

    async def once(target: _Site | None = None) -> Changes:
        with monkeypatch.context() as patch:
            # Back to the first remote, with no fetch.
            patch.setattr(sim.world.repos, "nudge", lambda *_: None)
            patch.setattr(sim.world.repos.pusher, "nudge", lambda *_: None)
            await sim.world.point(REPO)
        shutil.rmtree(folder)
        shutil.copytree(sim.world.root / "saved", folder)
        sim.git.load(saved)
        sim.world.stale()
        return await _at_a_wait(sim, monkeypatch, command, name, target)

    seen: set[tuple[str, int]] = set()
    places = []
    for site in (await once()).sites:
        if os.environ.get("HAGENT_ORIGIN_FULL") == "1" or not seen.issuperset(site):
            places.append(site)
        seen.update(site)
    assert len(places) > 10, places
    for site in places:
        await once(site)


async def test_a_stop_moves_all_refs_or_none(
    sim: Sim, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await sim.ready()
    origins = sim.world.repos.origins
    run_moves = origins.store._move
    started, go = asyncio.Event(), asyncio.Event()

    async def slow(repo: Path, steps: Any) -> None:
        # The move of the branches, not the one of the hidden refs before it.
        if any(" refs/heads/" in line for lines in steps for line in lines):
            started.set()
            await go.wait()
        await run_moves(repo, steps)

    monkeypatch.setattr(origins.store, "_move", slow)
    sim.person("main", sim.git.commit("second", first))
    sim.person("topic", first)
    fetch = asyncio.create_task(origins.refresh(sim.world.key(), sim.world.revision()))
    await started.wait()
    fetch.cancel()
    await asyncio.sleep(0)
    assert not fetch.done()
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await fetch
    assert sim.heads() == sim.github()


# ------------------------------------------------------------ a fetch


async def test_github_changes_or_loses_main(sim: Sim) -> None:
    """After the first contact, GitHub decides. The old commit stays."""
    first = await sim.ready()
    old, new = sim.git.commit("old", first), sim.git.commit("new", first)
    for branch in ("main", "fix"):
        assert await sim.push(branch, old) == "ok"
    sim.person("main", new)
    sim.person("fix", None)
    # The button does not put back what GitHub dropped.
    await sim.sync()
    assert sim.heads() == sim.github() == {"main": new}
    assert sim.refs()[REPLACED + "main"] == old
    assert (await sim.origin())["replaced"] == old
    # The app keeps the last ``main``. git takes no ``main`` beside ``main/topic``.
    sim.person("main", None)
    sim.person("main/topic", old)
    count = sim.git.started.count("push")
    sim.add("next", **{"main/topic": old, "fix": old})
    for name in (REPO, "next"):
        await sim.world.set(remote=name)
        await sim.sync()
        origin = await sim.origin()
        assert (origin["error"], origin["beside_main"]) == (None, 1)
        assert sim.heads()["main"] == new
    assert sim.git.started.count("push") == count
    sim.person("main/topic", None, "next")
    await sim.sync()
    assert sim.github("next") == sim.heads() == {"main": new, "fix": old}


async def test_github_is_down(sim: Sim) -> None:
    first = await sim.ready()
    sim.git.faults["fetch"] = "before"
    sim.world.stale()
    text = await sim.fetch()
    assert "hagent cannot reach the remote; nothing changed" in text
    # The text of git is only for the operator.
    assert "Could not resolve host" not in text
    count = sim.git.started.count("fetch")
    # The error holds for some seconds, and the timer waits longer.
    sim.world.fresh()
    assert "cannot reach" in await sim.fetch()
    sim.world.stale()
    await sim.world.repos.poll()
    await sim.world.repos.idle()
    assert sim.git.started.count("fetch") == count
    # The button does not wait, and a new remote does not either.
    await sim.sync()
    assert "remote_unreachable" in (await sim.origin())["error"]
    sim.git.faults.clear()
    sim.add("next", main=first)
    await sim.world.set(remote="next")
    assert (await sim.origin())["error"] is None


async def test_the_limits(sim: Sim, monkeypatch: pytest.MonkeyPatch) -> None:
    first = await sim.ready()
    origins, commit = sim.world.repos.origins, sim.git.commit("mine", first)
    limits: Any = origins.limits
    for small in ({"body_bytes": 10}, {"store_bytes": 1}, {"agent_bytes": 1}):
        monkeypatch.setattr(origins, "limits", replace(limits, **small))
        assert await sim.push("main", commit) != "ok"
    monkeypatch.setattr(origins, "limits", limits)
    monkeypatch.setattr(origin_module, "MAX_BRANCHES", 1)
    sim.person("topic", first)
    assert "above a limit of hagent" in await sim.fetch()
    assert (sim.github()["main"], sim.heads()) == (first, {"main": first})


# ------------------------------------------------------------ who can do what


async def test_a_machine_reaches_only_its_own_repositories(sim: Sim) -> None:
    """And it cannot choose the remote."""
    await sim.ready()
    one, two = sim.world.machines
    base = f"http://127.0.0.1:{two.port}/git"
    for name in (
        REPO,
        f"../{one.agent_id}/{REPO}",
        f"%2e%2e%2f{one.agent_id}%2f{REPO}",
        f"{one.agent_id}/{REPO}",
        f"{one.agent_id}%2f{REPO}",
        "%2e%2e",
        ".work",
    ):
        url = f"{base}/{name}.git/info/refs?service={UPLOAD}"
        async with sim.http.get(URL(url, encoded=True)) as response:
            assert response.status in {400, 404}, name
    for body in ({"remote": {"url": sim.world.host.url("other")}}, {"way": "origin"}):
        with pytest.raises(RepoError, match="the body takes only"):
            await sim.world.repos.register(one.agent_id, REPO, body)
