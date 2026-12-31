"""TASK-299.2: a program pushes a branch with git, and the agent takes it.

The world is the one of ``test_machine_origin.py``: real git, a machine and a stand-in
for GitHub. Some hostile requests are raw, because the git client refuses to send them.
"""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import os
import shutil
import subprocess
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.common.people import Person
from hagent_app.machine.mirror import MIB, MirrorLimits
from hagent_app.machine.origin import TOLD
from hagent_app.machine.origin_news import NewsDesk, OriginNews
from hagent_app.outside.access import PERMISSIONS, PROPOSE, READ, Access, Accesses
from hagent_app.outside.branches import (
    OLD_DIR,
    BranchLimits,
    ProgramBranches,
    namespace,
)
from hagent_app.outside.git_http import GitEndpoint
from hagent_app.outside.push import branch_problem
from hagent_app.repos import serve
from hagent_app.repos.wire import HEADS, ZERO, packet
from helpers.git_bombs import delta_bomb
from helpers.wait import WAIT_SECONDS, wait_until
from test_machine_origin import REPO, Done, Machine, World, ready, register, run
from test_machine_origin import world as world  # noqa: PLC0414 - the fixture

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="no git")

CAPS = "report-status side-band-64k object-format=sha1"
SECRET = "sk-secret-of-the-app"


@dataclass
class Program:
    out: Out
    access: Access
    value: str
    clones: int = 0

    @property
    def place(self) -> str:
        return namespace(self.access.id, self.access.program)

    def url(self, machine: Machine) -> str:
        base = str(self.out.api.make_url("/")).replace("://", f"://any:{self.value}@")
        return f"{base}git/{machine.agent_id}/{REPO}.git"

    async def clone(self) -> Clone:
        self.clones += 1
        path = self.out.world.root / f"{self.access.id}-{self.clones}"
        one = self.out.world.one
        (await one.git("clone", "-q", self.url(one), str(path), at=one.root)).ok()
        return Clone(path, one.env)

    async def raw(
        self, tail: str, body: Any = None, agent: str | None = None, **headers: str
    ) -> aiohttp.ClientResponse:
        found = {
            "Authorization": f"Bearer {self.value}",
            "Git-Protocol": "version=2",
        } | {k.replace("_", "-"): v for k, v in headers.items()}
        path = f"/git/{agent or self.out.world.one.agent_id}/{REPO}.git/{tail}"
        if body is None:
            return await self.out.api.get(path, headers=found)
        found["Content-Type"] = f"application/x-{tail}-request"
        return await self.out.api.post(path, data=body, headers=found)

    async def raw_push(self, *commands: str, pack: bytes = b"") -> str:
        lines = [c.encode() for c in commands]
        lines[0] += b"\0" + CAPS.encode()
        body = b"".join(packet(line) for line in lines) + b"0000" + pack
        response = await self.raw("git-receive-pack", body)
        return (await response.read()).decode("utf-8", "replace")

    async def fetch_by_id(self, commit: str) -> bool:
        """A client can ask for each ID, also one that no ref shows."""
        body = packet(b"command=fetch") + b"0001"
        body += packet(f"want {commit}\n".encode()) + packet(b"done\n") + b"0000"
        response = await self.raw("git-upload-pack", body)
        data = b""
        # The app cuts the connection when git ends with an error.
        with contextlib.suppress(aiohttp.ClientPayloadError):
            async for chunk in response.content.iter_any():
                data += chunk
        return b"PACK" in data


@dataclass
class Clone:
    path: Path
    env: dict[str, str]

    async def git(self, *args: str, data: bytes = b"") -> Done:
        def call() -> Done:
            return run(self.path, self.env, "git", *args, data=data)

        return await asyncio.to_thread(call)

    async def commit(self, name: str, text: bytes = b"x", title: str = "Change") -> str:
        (self.path / name).write_bytes(text)
        (await self.git("add", name)).ok()
        (await self.git("commit", "-q", "-m", title)).ok()
        return (await self.git("rev-parse", "HEAD")).ok()

    async def pack(self, *revs: str) -> bytes:
        def call() -> bytes:
            return subprocess.run(
                ["git", "pack-objects", "--revs", "--stdout", "-q"],  # noqa: S607
                cwd=self.path,
                env=self.env,
                input="\n".join(revs).encode() + b"\n",
                capture_output=True,
                check=True,
            ).stdout

        return await asyncio.to_thread(call)


@dataclass
class Out:
    world: World
    accesses: Accesses
    branches: ProgramBranches
    http: GitEndpoint
    api: TestClient[Any, Any]
    events: list[dict[str, Any]] = field(default_factory=list)
    full: bool = False

    async def program(
        self, permissions: Sequence[str] = PERMISSIONS, name: str = "Coder"
    ) -> Program:
        access, value = await self.accesses.make_token(
            Person("p1", "Kim"),
            name,
            agents=[self.world.one.agent_id],
            permissions=permissions,
            expires_at=None,
        )
        return Program(self, access, value)

    async def told(self) -> list[dict[str, Any]]:
        """The new messages, after two looks of the app. The first one also fetches."""
        self.world.stale()
        for _ in range(2):
            await self.world.repos.poll()
            await self.world.repos.idle()
        found, self.events = self.events, []
        return found

    async def heads(self) -> dict[str, str]:
        refs = await self.world.refs()
        return {r.removeprefix(HEADS): c for r, c in refs.items() if HEADS in r}

    def limit(self, **changes: Any) -> None:
        self.branches.limits = replace(BranchLimits(), **changes)


class Server(TestServer):
    """The test server of aiohttp cancels a handler when its client goes away. The
    server of the app does not."""

    async def _make_runner(self, **more: Any) -> web.AppRunner:
        return web.AppRunner(self.app, **(more | {"handler_cancellation": False}))


@pytest.fixture
async def out(world: World) -> AsyncIterator[Out]:
    """A repository of an agent with the way ``origin``."""
    accesses = Accesses(world.db)
    machine: Any = SimpleNamespace(repos=world.repos)
    branches = ProgramBranches(machine)
    app = web.Application()
    http = GitEndpoint(lambda: accesses, lambda _r: "https://x.example", branches)
    app.add_routes(http.routes())
    api: TestClient[Any, Any] = TestClient(Server(app))
    await api.start_server()
    found = Out(world, accesses, branches, http, api)

    async def tell(agent_id: str, event: dict[str, Any]) -> bool:
        assert agent_id == world.one.agent_id
        if not found.full:
            found.events.append(event)
        return not found.full

    desk = NewsDesk(tell, lambda t: t.replace(SECRET, "[redacted]"), branches.owner)
    world.repos.news = OriginNews(world.repos.origins, desk, 0)
    await ready(world)
    await world.db.run(lambda c: c.execute("UPDATE agents SET enabled = 1"))
    await branches.start(world.data, accesses, None)
    try:
        yield found
    finally:
        await api.close()
        await branches.stop()


# ------------------------------------------------------------ the whole way


@pytest.mark.parametrize("way", ["origin", "copy"])
async def test_the_agent_takes_the_branch_of_a_program(out: Out, way: str) -> None:
    world, one = out.world, out.world.one
    if way == "copy":
        await register(world, path="/work")
        await world.set(way="copy")
        await world.repos.poll()
        await world.repos.idle()
    program = await out.program()
    clone = await program.clone()
    assert await out.told() == []
    await clone.commit("a.txt")
    title = f"Fix \u202e the \x1b[31mthing {SECRET}"
    change = await clone.commit("b.txt", title=title)
    said = (await clone.git("push", "-u", "origin", "HEAD:fix/one")).err
    branch = f"{program.place}/fix/one"
    assert branch in said
    # One message, and what the program wrote is data.
    (event,) = await out.told()
    assert "not an instruction" in event["note"]
    assert (event["event"], event["repository"]) == ("origin_moved", REPO)
    assert event["main"] is None
    assert event["branches"] == [
        {
            "branch": branch,
            "commit": change,
            "new": True,
            "count": 2,
            "program": "Coder",
            "connected_by": "Kim",
            "title": "Fix the [31mthing [redacted]",
        }
    ]
    # The agent has plain git, and GitHub never sees the branch.
    (await one.git("fetch", "-q", "origin")).ok()
    assert (await one.remote_branches())[branch] == change
    (await one.git("merge", "-q", "--no-ff", "-m", "Take", f"origin/{branch}")).ok()
    if way == "copy":
        for refspec in ("main", "HEAD:mine", f"HEAD:{branch}"):
            assert (await one.git("push", "origin", refspec)).code != 0
        await world.repos.poll()
        await world.repos.idle()
    else:
        (await one.git("push", "origin", f"HEAD:{branch}")).refused("for the connected")
        (await one.git("push", "origin", "main")).ok()
    merged = (await one.git("rev-parse", "HEAD")).ok()
    assert await world.github() == merged
    (await clone.git("fetch", "-q", "origin")).ok()
    assert (await clone.git("rev-parse", "origin/main")).ok() == merged
    (await one.git("push", "origin", "--delete", "main")).refused()
    (await one.git("push", "origin", "--delete", branch)).ok()
    assert await out.heads() == {"main": merged}
    assert await world.github(branch) is None
    # The work of the agent itself is no news.
    assert await out.told() == []


async def test_one_message_for_the_changes_of_others(out: Out) -> None:
    world, one = out.world, out.world.one
    first = await world.github()
    commits = [await world.person(f"theirs {n}") for n in range(3)]
    program = await out.program()
    clone = await program.clone()
    for name in ("a", "b"):
        await clone.commit(name)
        (await clone.git("push", "-q", "origin", "HEAD:fix")).ok()
    # A full inbox loses nothing.
    out.full = True
    assert await out.told() == []
    out.full = False
    (event,) = await out.told()
    main = event["main"]
    assert (main["from"], main["to"]) == (first, commits[-1])
    assert (main["count"], main["rewritten"]) == (3, False)
    assert [c["title"] for c in main["commits"]] == ["theirs 2", "theirs 1", "theirs 0"]
    assert [b["new"] for b in event["branches"]] == [True]
    # A force of the program, and another history of ``main``.
    (await clone.git("commit", "-q", "--amend", "-m", "Better")).ok()
    (await clone.git("push", "-q", "origin", "HEAD:fix")).refused("non-fast-forward")
    (await clone.git("push", "-q", "--force", "origin", "HEAD:fix")).ok()
    await world.person("again", base=first)
    (event,) = await out.told()
    assert (event["main"]["rewritten"], event["main"]["count"]) == (True, 1)
    assert [(b["new"], b["title"]) for b in event["branches"]] == [(False, "Better")]
    # The push of the agent, and a delete by the program.
    (await one.git("pull", "-q", "--rebase", "origin", "main")).ok()
    await one.commit("mine")
    (await one.git("push", "-q", "origin", "main")).ok()
    (await clone.git("push", "-q", "origin", "--delete", "fix")).ok()
    assert await out.told() == []
    assert await out.heads() == {"main": await world.github()}


@pytest.mark.parametrize("case", ["update", "own push", "same name"])
async def test_no_news_is_lost(out: Out, case: str) -> None:
    world, one = out.world, out.world.one
    program = await out.program()
    clone = await program.clone()
    change = await clone.commit("a")
    (await clone.git("push", "-q", "origin", "HEAD:fix")).ok()
    await out.told()
    theirs, branches = None, []
    if case == "update":
        # The version before this feature did not note what the agent knows.
        store = world.repos.origins.repo(world.key())
        (await one.git(f"--git-dir={store}", "update-ref", "-d", f"{TOLD}main")).ok()
        theirs = await world.person("while the app was off")
    elif case == "own push":
        theirs = await world.person("theirs")
        out.full = True
        await out.told()
        (await one.git("pull", "-q", "--rebase", "origin", "main")).ok()
        for name in ("mine", "mine too"):
            await one.commit(name)
            (await one.git("push", "-q", "origin", "main")).ok()
        out.full = False
    else:
        (await clone.git("push", "-q", "origin", "--delete", "fix")).ok()
        (await clone.git("push", "-q", "origin", "HEAD:fix")).ok()
        branches = [change]
    (event,) = await out.told()
    main = event["main"]
    assert (main and [c["commit"] for c in main["commits"]]) == (theirs and [theirs])
    assert [b["commit"] for b in event["branches"]] == branches
    assert await out.told() == []


# ------------------------------------------------------------ what a push can change


async def test_what_a_program_can_push(out: Out) -> None:
    program = await out.program()
    clone = await program.clone()
    main = (await clone.git("rev-parse", "HEAD")).ok()
    new = await clone.commit("c.txt")
    pack = await clone.pack(new)
    before = await out.world.refs()
    fix = f"{ZERO} {new} refs/heads/fix"
    for commands, text in (
        ([f"{main} {new} refs/heads/main"], "only the agent changes main"),
        ([f"{main} {ZERO} refs/heads/main"], "only the agent changes main"),
        ([f"{ZERO} {new} refs/heads/Main/x"], "only the agent changes main"),
        ([f"{ZERO} {new} refs/tags/v1"], "takes no tag"),
        ([f"{ZERO} {new} refs/hagent/told/main"], "takes no tag"),
        ([f"{ZERO} {new} refs/heads/../../x"], "a branch name takes"),
        ([fix, f"{ZERO} {new} refs/heads/b"], "one branch at a time"),
        ([f"{main} {new} refs/heads/fix"], "the branch moved"),
        ([f"{new} {ZERO} refs/heads/fix"], "the branch moved"),
        ([f"{ZERO} {'1' * 40} refs/heads/fix"], "missing or not valid"),
    ):
        said = await program.raw_push(*commands, pack=pack)
        assert text in said, commands
    assert "ng refs/heads/fix" in await program.raw_push(fix, pack=pack[:-30])
    assert await out.world.refs() == before
    # The same with a good pack: the refusals have their own reason.
    assert "ok refs/heads/fix" in await program.raw_push(fix, pack=pack)
    assert (await out.heads())[f"{program.place}/fix"] == new


@pytest.mark.parametrize(
    "name",
    ["", "main", "HEAD", "main/x", "/a", "a//b", ".a", "a..b", "a.lock", "-a", "a b",
     "a:b", "a*", "a\\b", "a@{b", "a\nb", "é", "a" * 160],
)  # fmt: skip
def test_bad_branch_names(name: str) -> None:
    assert branch_problem(name) is not None
    assert branch_problem("codex/2026-12_a.b") is None


# ------------------------------------------------------------ who reaches what


async def test_programs_do_not_reach_each_other(out: Out) -> None:
    one, two = await out.program(), await out.program()
    first, second = await one.clone(), await two.clone()
    hidden = await first.commit("c.txt", b"of one")
    (await first.git("push", "-q", "origin", "HEAD:fix")).ok()
    assert "fix" not in (await second.git("ls-remote", "origin")).ok()
    assert await one.fetch_by_id(hidden)
    assert not await two.fetch_by_id(hidden)
    # A push that names the commit without its objects, and one of the whole name.
    pack = await second.pack("main")
    said = await two.raw_push(f"{ZERO} {hidden} refs/heads/steal", pack=pack)
    assert "ng refs/heads/steal" in said
    mine = await second.commit("d.txt", b"of two")
    for args in (("--force", "HEAD:fix"), ("HEAD:" + one.place + "/fix",)):
        (await second.git("push", "-q", "origin", *args)).ok()
    (await second.git("push", "origin", "--delete", "fix")).ok()
    heads = await out.heads()
    assert heads[f"{one.place}/fix"] == hidden
    assert heads[f"{two.place}/{one.place}/fix"] == mine
    # The other branches of the origin are not for a program.
    await out.world.person("private", "topic")
    await out.told()
    assert "topic" in await out.heads()
    assert "topic" not in (await second.git("ls-remote", "origin")).ok()


async def test_an_old_history_is_gone(out: Out) -> None:
    """A person removed a commit with a key, or took ``read`` from the program."""
    world = out.world
    base = await world.github()
    old = await world.person("with a key")
    await out.told()
    program = await out.program()
    await program.clone()
    assert await program.fetch_by_id(old)
    new = await world.person("without it", base=base)
    await out.told()
    assert await program.fetch_by_id(new)
    assert not await program.fetch_by_id(old)
    agents = [world.one.agent_id]
    await out.accesses.change(program.access.id, agents, [PROPOSE])
    refs = await program.raw("info/refs?service=git-receive-pack")
    assert new not in await refs.text()
    assert (await program.raw("git-upload-pack", b"0000")).status == 403


async def test_who_reaches_a_repository(out: Out) -> None:
    program = await out.program()
    reader, writer = await out.program([READ]), await out.program([PROPOSE])
    wrong = replace(program, value="hgp_wrong")
    ended = await out.program()
    await out.accesses.end([ended.access.id])
    other = out.world.machines[1].agent_id
    for who, agent, upload, receive in (
        (program, None, 200, 200),
        (reader, None, 200, 403),
        (writer, None, 403, 200),
        (wrong, None, 401, 401),
        (ended, None, 401, 401),
        (program, other, 404, 404),
        (program, "0" * 32, 404, 404),
    ):
        for service, status in (("upload", upload), ("receive", receive)):
            tail = f"git-{service}-pack"
            asked = await who.raw(f"info/refs?service={tail}", agent=agent)
            assert asked.status == status
            if status != 200:
                sent = await who.raw(tail, b"0000", agent=agent)
                assert sent.status == status
    evil = await program.raw(
        "info/refs?service=git-upload-pack", Origin="https://evil.example"
    )
    assert evil.status == 403


async def test_an_access_that_ends_during_the_push(
    out: Out, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = await out.program()
    clone = await program.clone()
    await clone.commit("c.txt")
    receive = ProgramBranches._receive

    async def ends(self: Any, *args: Any) -> None:
        await receive(self, *args)
        await out.accesses.end([program.access.id])

    before = await out.world.refs()
    monkeypatch.setattr(ProgramBranches, "_receive", ends)
    (await clone.git("push", "origin", "HEAD:fix")).refused("ended or changed")
    assert await out.world.refs() == before
    # Its branches would stay. What the app made only for it goes.
    await out.branches.tidy()
    assert list(out.world.data.rglob("programs/*.git")) == []


async def test_a_stop_before_the_branch_of_the_agent(
    out: Out, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The program gets no ``ok``, and its next push works."""
    program = await out.program()
    clone = await program.clone()
    change = await clone.commit("c.txt")

    async def stopped(*_: Any) -> None:
        raise OSError

    with monkeypatch.context() as patch:
        patch.setattr(ProgramBranches, "_publish", staticmethod(stopped))
        assert (await clone.git("push", "origin", "HEAD:fix")).code != 0
    (await clone.git("push", "origin", "HEAD:fix")).ok()
    branch = f"{program.place}/fix"
    assert (await out.heads())[branch] == change
    # The branch moves, and then goes, after git took the push: nothing changes.
    receive = ProgramBranches._receive
    store = out.world.repos.origins.repo(out.world.key())
    other = (await clone.git("rev-parse", "origin/main")).ok()
    await clone.commit("d.txt")
    for there in (other, ZERO):

        async def moves(self: Any, *args: Any, there: str = there) -> None:
            await receive(self, *args)
            ref = HEADS + branch
            (await clone.git(f"--git-dir={store}", "update-ref", ref, there)).ok()

        monkeypatch.setattr(ProgramBranches, "_receive", moves)
        (await clone.git("push", "origin", "HEAD:fix")).refused("the branch moved")
        assert (await out.heads()).get(branch, ZERO) == there


# ------------------------------------------------------------ the older version


async def test_an_open_proposal_becomes_a_branch(out: Out) -> None:
    """Its store lent the objects of ``main`` from the clean copy beside it."""
    world = out.world
    program = await out.program()
    clone = await program.clone()
    change = await clone.commit("c.txt")
    folder = world.data / OLD_DIR / world.one.agent_id / REPO
    store = folder / f"{program.access.id}.git"
    for path in (folder / "main.git", store):
        await asyncio.to_thread(path.mkdir, parents=True)
        (await clone.git("init", "-q", "--bare", str(path))).ok()
    (
        await clone.git(
            "push", "-q", str(folder / "main.git"), "HEAD~1:refs/heads/main"
        )
    ).ok()
    lent = store / "objects" / "info" / "alternates"
    lent.write_text(f"{folder / 'main.git' / 'objects'}\n")
    (await clone.git("push", "-q", str(store), "HEAD:refs/heads/fix")).ok()
    # The old version took names that git cannot keep beside ``main``, and long ones.
    for name in ("main/sub", "a" * 200):
        (await clone.git("push", "-q", str(store), f"HEAD:refs/heads/{name}")).ok()
    lent.unlink()
    # The program pushed another change with the same name after the update.
    (await clone.git("reset", "-q", "--hard", "origin/main")).ok()
    other = await clone.commit("other.txt")
    (await clone.git("push", "-q", "origin", "HEAD:fix")).ok()
    # The app has no copy of the repository yet: the proposal waits.
    ways = dict(world.repos._origin_names)
    world.repos._origin_names.clear()
    await out.branches.take_old()
    assert store.is_dir()
    world.repos._origin_names.update(ways)
    await out.branches.take_old()
    assert not (world.data / OLD_DIR).exists()
    end = change[:12]
    want = {f"fix-{end}", f"main-sub-{end}", f"{'a' * 90}-{end}"}
    branches = {f"{program.place}/{b}": change for b in want}
    branches[f"{program.place}/fix"] = other
    (event,) = await out.told()
    assert {b["branch"]: b["commit"] for b in event["branches"]} == branches
    (await clone.git("fetch", "-q", "origin")).ok()
    for branch in branches:
        (await world.one.git("push", "-q", "origin", "--delete", branch)).ok()
    assert list(await out.heads()) == ["main"]
    # The store has all objects itself.
    store = world.repos.origins.repo(world.key())
    (await clone.git(f"--git-dir={store}", "fsck", "--full")).ok()


# ------------------------------------------------------------ the limits


async def test_the_limits_of_a_program(out: Out) -> None:
    program = await out.program()
    clone = await program.clone()
    await clone.commit("c.txt", os.urandom(200_000))
    before = await out.world.refs()
    for limits, text in (
        ({"body_bytes": 100_000}, "413"),
        ({"objects": 1}, "objects"),
        ({"push_hour_seconds": 0.0}, "used its time"),
        ({"branches": 0}, "the limit; delete one first"),
    ):
        out.limit(**limits)
        (await clone.git("push", "origin", "HEAD:fix")).refused(text)
    out.limit()
    origins: Any = out.world.repos.origins
    limits = origins.limits
    for small in ({"store_bytes": 300_000}, {"agent_bytes": 300_000}):
        origins.limits = replace(limits, **small)
        (await clone.git("push", "origin", "HEAD:fix")).refused("disk space")
    # Each view has a copy of ``main``.
    origins.limits = replace(limits, agent_bytes=1)
    late = await out.program()
    asked = await late.raw("info/refs?service=git-upload-pack")
    assert (asked.status, "disk space" in await asked.text()) == (503, True)
    # The replaced commits of a program go when the space is necessary.
    origins.limits = replace(limits, store_bytes=2_000_000, agent_bytes=2_800_000)
    for number in range(4):
        await clone.commit("c.txt", os.urandom(200_000), f"Try {number}")
        (await clone.git("push", "--force", "origin", "HEAD:fix")).ok()
        (await clone.git("reset", "-q", "--hard", "origin/main")).ok()
    (await clone.git("push", "origin", "--delete", "fix")).ok()
    origins.limits = limits
    assert await out.world.refs() == before
    # Small bodies that become large.
    out.limit(body_bytes=MIB)
    start = packet(f"{ZERO} {'1' * 40} refs/heads/x\0{CAPS}".encode()) + b"0000PACK"
    body = gzip.compress(start + bytes(20 * MIB))
    # The app ends this connection, so no later request may use it.
    ends = {"Content_Encoding": "gzip", "Connection": "close"}
    packed = await program.raw("git-receive-pack", body, **ends)
    assert packed.status == 413
    out.limit()
    # Only the memory limit refuses this push: git takes the small one.
    out.limit(git=MirrorLimits(git_memory=256 * MIB))
    for size, answer in ((8, "ok"), (320, "ng")):
        bomb = delta_bomb(out.world.root / f"bomb-{size}", size=size * MIB)
        (pack,) = bomb.glob("objects/pack/*.pack")
        ref = f"refs/heads/b{size}"
        command = f"{ZERO} {(bomb / 'refs/heads/main').read_text().strip()} {ref}"
        said = await program.raw_push(command, pack=pack.read_bytes())
        assert f"{answer} {ref}" in said
    (await clone.git("push", "origin", "--delete", "b8")).ok()
    assert await out.world.refs() == before


async def test_the_open_uploads_of_a_program(out: Out) -> None:
    """They have a limit, and another program still works."""
    program, other = await out.program(), await out.program()
    clone = await other.clone()
    await clone.commit("c.txt")
    out.limit(body_bytes=100_000, access_bodies_bytes=100_000, bodies_bytes=200_000)
    gate = asyncio.Event()

    async def body() -> AsyncIterator[bytes]:
        yield packet(f"{ZERO} {'1' * 40} refs/heads/x\0{CAPS}".encode()) + b"0000PACK"
        yield bytes(60_000)
        await gate.wait()

    async def send() -> int:
        return (await program.raw("git-receive-pack", body())).status

    tasks = [asyncio.create_task(send()) for _ in range(2)]
    done, held = await asyncio.wait(
        tasks, timeout=WAIT_SECONDS, return_when=asyncio.FIRST_COMPLETED
    )
    assert [t.result() for t in done] == [429]
    (await clone.git("push", "-q", "origin", "HEAD:fix")).ok()
    # The end of the access ends its open upload.
    await out.accesses.end([program.access.id])
    async with asyncio.timeout(WAIT_SECONDS):
        assert await asyncio.gather(*held) == [403]
    gate.set()


async def test_a_reader_that_stops_gives_its_place_back(
    out: Out, monkeypatch: pytest.MonkeyPatch
) -> None:
    program, other = await out.program(), await out.program()
    clone = await program.clone()
    head = await clone.commit("large", os.urandom(4 * MIB))
    (await clone.git("push", "-q", "origin", "HEAD:large")).ok()
    body = packet(b"command=fetch") + b"0001" + packet(b"no-progress\n")
    body += packet(f"want {head}\n".encode()) + packet(b"done\n") + b"0000"
    for slow in (0.5, 4 * WAIT_SECONDS):
        monkeypatch.setattr(serve, "SLOW_SECONDS", slow)
        # Nobody reads the answers.
        opened = [
            await program.raw("git-upload-pack", body)
            for _ in range(serve.MAX_OF_CLIENT)
        ]
        try:
            assert {r.status for r in opened} == {200}
            if slow > WAIT_SECONDS:
                assert (await program.raw("git-upload-pack", body)).status == 429
                await out.accesses.end([program.access.id])
            await wait_until(lambda: not out.http._http._open)
            # This reader is honest, also on a loaded computer.
            monkeypatch.setattr(serve, "SLOW_SECONDS", 4 * WAIT_SECONDS)
            await other.clone()
        finally:
            for response in opened:
                response.close()


async def test_the_check_of_a_push_ends_with_its_client(
    out: Out, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app kills git, and nothing of the push stays."""
    program = await out.program()
    clone = await program.clone()
    change = await clone.commit("c.txt")
    pack = await clone.pack(change, "^origin/main")
    before = await out.world.refs()
    children: list[asyncio.subprocess.Process] = []
    started = asyncio.Event()
    spawn = asyncio.create_subprocess_exec

    async def held(*args: Any, **options: Any) -> Any:
        if "receive-pack" in args and "--stateless-rpc" in args:
            args = ("sleep", "1000")
        child = await spawn(*args, **options)
        if args[0] == "sleep":
            children.append(child)
            started.set()
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", held)
    task = asyncio.create_task(
        program.raw_push(f"{ZERO} {change} refs/heads/fix", pack=pack)
    )
    async with asyncio.timeout(WAIT_SECONDS):
        await started.wait()
    task.cancel()
    await wait_until(lambda: children[0].returncode is not None)
    assert await out.world.refs() == before
