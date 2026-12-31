"""TASK-274.4: programs clone a repository of an agent and propose changes with git.

The client is the real git program, over HTTP to a real server. The mirror is a real
bare repository, and the machine of the agent is the fake of ``test_machine_chat``.
Some hostile requests are raw: the git client refuses to send them.
"""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent, store
from hagent_app.backup.gate import GIT_WRITES
from hagent_app.common.people import Person
from hagent_app.http.server import _error_middleware
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.machine.mirror import INCOMING, MIB
from hagent_app.machine.repos import delete_repo, put_repo
from hagent_app.outside.access import PERMISSIONS, PROPOSE, Access, Accesses
from hagent_app.outside.git_http import GitEndpoint
from hagent_app.outside.mcp import McpEndpoint
from hagent_app.outside.proposals import (
    NO_CHANGE,
    Proposal,
    ProposalError,
    Proposals,
    _select,
)
from hagent_app.outside.push import branch_problem, rule
from hagent_app.outside.service import OutsideService
from hagent_app.outside.stores import StoreLimits
from hagent_app.repos import serve as git_http
from hagent_app.repos.serve import MAX_OF_CLIENT
from hagent_app.repos.wire import packet, read_push
from hagent_app.skills import fetch
from helpers.fake_incus import short_dir
from helpers.git_bombs import delta_bomb
from helpers.wait import WAIT_SECONDS, wait_until
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="no git")

ORIGIN = "https://hagent.example"
REPO = "work"
ZERO = "0" * 40
CAPS = "report-status side-band-64k object-format=sha1"
LIMITS = StoreLimits()


class GitError(Exception):
    pass


def _git(folder: Path, *args: str, data: bytes | None = None) -> bytes:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(folder),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        **{
            f"GIT_{who}_{what}": value
            for who in ("AUTHOR", "COMMITTER")
            for what, value in (("NAME", "t"), ("EMAIL", "t@example.invalid"))
        },
    }
    done = subprocess.run(  # noqa: S603 - the test git command
        ["git", *args],  # noqa: S607
        cwd=folder,
        env=env,
        input=data,
        capture_output=True,
        # Only a guard against a hang: a busy host needs more than a minute.
        timeout=180,
        check=False,
    )
    if done.returncode:
        raise GitError(done.stderr.decode())
    # git shows the answer of the server on stderr.
    return done.stdout or done.stderr


async def git(folder: Path, *args: str, data: bytes | None = None) -> str:
    out = await asyncio.to_thread(_git, folder, *args, data=data)
    return out.decode().strip()


def _start(branch: str = "fix") -> bytes:
    """The start of a push that the app takes: the rest is the pack."""
    command = f"{ZERO} {'1' * 40} refs/heads/{branch}".encode() + b"\0" + CAPS.encode()
    return packet(command) + b"0000PACK" + struct.pack(">II", 2, 1)


def _rmtree(path: Path) -> Callable[[], None]:
    return lambda: shutil.rmtree(path)


async def commit(
    repo: Path, name: str, text: str | bytes = "x", title: str = "Change"
) -> str:
    path = repo / name
    await asyncio.to_thread(
        path.write_bytes, text.encode() if isinstance(text, str) else text
    )
    await git(repo, "add", name)
    await git(repo, "commit", "-q", "-m", title)
    return await git(repo, "rev-parse", "HEAD")


@dataclass
class Program:
    git: Git
    access: Access
    value: str

    def url(self, agent: Agent, name: str = REPO) -> str:
        base = str(self.git.api.make_url("/")).replace("://", f"://any:{self.value}@")
        return f"{base}git/{agent.id}/{name}.git"

    async def clone(self, agent: Agent, *more: str) -> Path:
        self.git.clones += 1
        folder = self.git.root / f"clone-{self.git.clones}"
        await git(self.git.root, "clone", "-q", *more, self.url(agent), str(folder))
        return folder

    async def raw(
        self, agent_id: str, tail: str, body: bytes | None = None, **headers: Any
    ) -> aiohttp.ClientResponse:
        found = {"Authorization": f"Bearer {self.value}"} | {
            k.replace("_", "-"): v for k, v in headers.items()
        }
        path = f"/git/{agent_id}/{REPO}.git/{tail}"
        if body is None:
            return await self.git.api.get(path, headers=found)
        found.setdefault("Content-Type", f"application/x-{tail}-request")
        return await self.git.api.post(path, data=body, headers=found)

    async def raw_push(self, agent: Agent, *commands: str, pack: bytes) -> str:
        """Send a command list. Return the report."""
        lines = [c.encode() for c in commands]
        lines[0] += b"\0" + CAPS.encode()
        body = b"".join(packet(line) for line in lines) + b"0000" + pack
        response = await self.raw(agent.id, "git-receive-pack", body)
        return (await response.read()).decode("utf-8", "replace")

    async def tool(self, name: str, **args: Any) -> Any:
        params = {"name": name, "arguments": args}
        response = await self.git.api.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params},
            headers={"Authorization": f"Bearer {self.value}"},
        )
        result = (await response.json())["result"]
        return result.get("structuredContent") or result["content"][0]["text"]


@dataclass
class Git:
    env: Env
    accesses: Accesses
    service: OutsideService
    proposals: Proposals
    api: TestClient[Any, Any]
    root: Path
    clones: int = 0
    # The events of the UI topic.
    events: list[str] = field(default_factory=list)

    async def program(
        self, *agents: Agent, permissions: Sequence[str] = PERMISSIONS
    ) -> Program:
        access, value = await self.accesses.make_token(
            Person("p1", "Kim"),
            "Coder",
            agents=[a.id for a in agents],
            permissions=permissions,
            expires_at=None,
        )
        return Program(self, access, value)

    async def agent(self, name: str = "Garden") -> Agent:
        """An agent with a mirrored repository of two commits."""
        agent = await self.env.machine_agent(name=name)
        await self.register(agent)
        source = self.source(agent)
        source.mkdir()
        await git(source, "init", "-q", "-b", "main")
        await commit(source, "a.txt", "one", "First")
        await commit(source, "b.txt", "two", "Second")
        await self.mirror(agent)
        return agent

    async def register(self, agent: Agent) -> None:
        now = self.env.clock().isoformat()
        await self.env.h.db.run(lambda c: put_repo(c, agent.id, REPO, "/srv/work", now))

    def source(self, agent: Agent) -> Path:
        """The repository in the machine."""
        return self.root / f"source-{agent.id}"

    def mirror_dir(self, agent: Agent) -> Path:
        repos = self.env.machine.repos
        assert repos is not None
        return repos.mirror.paths(agent.id, REPO).mirror

    async def mirror(self, agent: Agent, *, again: bool = False) -> None:
        """What a sync does. ``again``: the agent registered another history."""
        path = self.mirror_dir(agent)
        if again:
            await asyncio.to_thread(shutil.rmtree, path)
        path.with_name("home").mkdir(parents=True, exist_ok=True)
        if not path.exists():
            await git(self.root, "init", "-q", "--bare", "-b", "main", str(path))
        await git(self.source(agent), "push", "-q", str(path), "main:main")
        self.proposals.nudge(agent.id, REPO)
        await self.proposals._refresh(agent.id, REPO)

    async def rows(self, agent: Agent) -> list[Proposal]:
        """Newest first."""
        return await self.env.h.db.run(lambda c: _select(c, "agent_id = ?", agent.id))

    async def messages(self, agent: Agent, count: int) -> list[dict[str, Any]]:
        """The data of the messages, once there are ``count``."""
        for _ in range(400):
            rows = await self.env.db(
                "SELECT data FROM machine_inbox WHERE agent_id = ? ORDER BY id",
                agent.id,
            )
            if len(rows) >= count:
                break
            await asyncio.sleep(0.02)
        # One more pass, for a message too many.
        await self.proposals.tell_agents()
        rows = await self.env.db(
            "SELECT data FROM machine_inbox WHERE agent_id = ? ORDER BY id", agent.id
        )
        assert len(rows) == count
        return [json.loads(r["data"]) for r in rows]

    def store(self, agent: Agent, access: Access) -> Path:
        return self.folder(agent) / f"{access.id}.git"

    def folder(self, agent: Agent) -> Path:
        return self.proposals.work.parent / agent.id / REPO

    async def restart(self) -> None:
        """Stop the proposals and start them again on the same disk."""
        await self.proposals.stop()
        await self.start()

    async def start(self) -> None:
        await self.proposals.start(
            self.env.h.db, self.root / "data", self.accesses, self.service
        )

    @asynccontextmanager
    async def socket(self, agent: Agent) -> AsyncIterator[Path]:
        """The socket of a channel that has only the proposals."""

        async def facts(_agent_id: str) -> dict[str, Any]:
            return {}

        server = ChannelServer(facts, ChannelServices(proposals=self.proposals))
        async with short_dir() as folder:
            sock = folder / "a.sock"
            await server.open(agent.id, sock, None)
            try:
                yield sock
            finally:
                await server.close_all()

    @asynccontextmanager
    async def channel(self, agent: Agent) -> AsyncIterator[Channel]:
        async with self.socket(agent) as sock:
            connector = aiohttp.UnixConnector(path=str(sock))
            async with aiohttp.ClientSession(connector=connector) as session:
                yield Channel(session)


@dataclass
class Channel:
    session: aiohttp.ClientSession

    async def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        async with self.session.request(
            method, f"http://hagent{path}", json=body
        ) as response:
            data = await response.read()
            if response.content_type == "application/json":
                return response.status, json.loads(data)
            return response.status, data


class Server(TestServer):
    """The test server of aiohttp cancels a handler when its client goes away. The
    server of the app does not."""

    async def _make_runner(self, **more: Any) -> web.AppRunner:
        return web.AppRunner(self.app, **(more | {"handler_cancellation": False}))


@pytest.fixture
async def out(env: Env, tmp_path: Path) -> AsyncIterator[Git]:
    accesses = Accesses(env.h.db)
    events: list[str] = []
    proposals = Proposals(env.machine, changed=lambda: events.append("programs"))
    service = OutsideService(
        env.h.db,
        accesses,
        submit=env.router.submit,
        cancel=env.router.cancel,
        machine=env.machine,
        secrets=lambda: ["sk-secret-of-the-app"],
        proposals=proposals.of_program,
    )
    accesses.on_less = service.drop_waiting
    app = web.Application(middlewares=[_error_middleware])
    app.add_routes(GitEndpoint(lambda: accesses, lambda _r: ORIGIN, proposals).routes())
    app.add_routes(
        McpEndpoint(lambda: (accesses, service), lambda _r: ORIGIN, "1").routes()
    )
    api: TestClient[Any, Any] = TestClient(Server(app))
    await api.start_server()
    root = tmp_path / "git"
    root.mkdir()
    found = Git(env, accesses, service, proposals, api, root, events=events)
    await found.start()
    try:
        yield found
    finally:
        await api.close()
        await proposals.stop()


def _limit(out: Git, **changes: Any) -> None:
    """Change the limits of the running parts."""
    out.proposals.limits = replace(LIMITS, **changes)
    assert out.proposals._stores is not None
    out.proposals._stores.limits = out.proposals.limits


async def _pack(repo: Path, *revs: str) -> bytes:
    """A pack with everything that the revisions reach."""
    data = "\n".join(revs).encode() + b"\n"
    return await asyncio.to_thread(
        _git, repo, "pack-objects", "--revs", "--stdout", "-q", data=data
    )


# ------------------------------------------------------- the whole way


async def test_a_proposal_goes_from_the_program_to_main(out: Git) -> None:
    agent = await out.agent()
    program = await out.program(agent)
    clone = await program.clone(agent)
    assert await git(clone, "branch", "-r", "--format=%(refname)") == (
        "refs/remotes/origin/HEAD\nrefs/remotes/origin/main"
    )
    title = "Fix \u202e the \x1b[31mthing sk-secret-of-the-app"
    change = await commit(clone, "c.txt", "three", title)
    said = await git(clone, "push", "origin", "HEAD:refs/heads/fix/one")
    (row,) = await out.rows(agent)
    assert f"hagent made the proposal {row.id}" in said
    assert (row.branch, row.commit, row.state) == ("fix/one", change, "open")
    assert row.title == "Fix the [31mthing [redacted]"
    assert (row.program, row.user_name) == ("Coder", "Kim")

    (message,) = await out.messages(agent, 1)
    assert message["outside"]["program"] == "Coder"
    assert 'connected by "Kim"' in message["text"]
    assert f"/hagent/bin/hagent-cli proposal bundle {row.id}" in message["text"]
    # No command holds a text of the program.
    commands = [x for x in message["text"].splitlines() if x.startswith("  ")]
    assert len(commands) == 5
    assert not any("fix" in c or "Coder" in c for c in commands)

    source = out.source(agent)
    async with out.channel(agent) as channel:
        status, listed = await channel.call("GET", "/proposals")
        assert (status, [p["id"] for p in listed["proposals"]]) == (200, [row.id])
        status, one = await channel.call("GET", f"/proposals/{row.id}")
        assert (status, one["base"]) == (200, await git(source, "rev-parse", "main"))
        status, data = await channel.call("GET", f"/proposals/{row.id}/bundle")
        assert status == 200
        await asyncio.to_thread((source / "x.bundle").write_bytes, data)
        ref = f"refs/proposals/{row.id}"
        await git(source, "fetch", "-q", "x.bundle", f"+{ref}:{ref}")
        assert await git(source, "diff", "--name-only", f"main...{ref}") == "c.txt"
        await git(source, "merge", "-q", "--no-ff", "-m", "Take it", ref)
        await out.mirror(agent)
        status, one = await channel.call("GET", f"/proposals/{row.id}")
        assert one["state"] == "merged"
        assert (await channel.call("GET", "/proposals"))[1] == {"proposals": []}
        status, body = await channel.call("GET", f"/proposals/{row.id}/bundle")
        assert (status, body["error"]["code"]) == (409, "conflict")
    (mine,) = (await program.tool("list_proposals"))["proposals"]
    assert (mine["id"], mine["state"]) == (row.id, "merged")
    assert "base" not in mine
    await git(clone, "pull", "-q", "origin", "main")
    assert (clone / "c.txt").exists()


async def test_the_list_of_agents_has_the_address(out: Git) -> None:
    agent = await out.agent()
    reader = await out.program(agent, permissions=["read"])
    other = await out.program(agent, permissions=["message", "propose"])
    (found,) = (await reader.tool("list_agents"))["agents"]
    assert found["repositories"] == [REPO]
    assert found["git_urls"] == {REPO: f"{ORIGIN}/git/{agent.id}/{REPO}.git"}
    (found,) = (await other.tool("list_agents"))["agents"]
    assert "git_urls" not in found
    assert str(await reader.tool("list_proposals")).startswith("no_permission")


async def test_a_second_push_updates_the_proposal(out: Git) -> None:
    agent = await out.agent()
    clone = await (await out.program(agent)).clone(agent)
    await commit(clone, "c.txt")
    await git(clone, "push", "-q", "origin", "HEAD:fix")
    (first,) = await out.rows(agent)
    await out.messages(agent, 1)
    second = await commit(clone, "d.txt")
    await git(clone, "push", "-q", "origin", "HEAD:fix")
    (row,) = await out.rows(agent)
    assert (row.id, row.commit) == (first.id, second)
    assert second in (await out.messages(agent, 2))[1]["text"]
    # Another history of the branch needs the force of the client, as everywhere.
    await git(clone, "commit", "-q", "--amend", "-m", "Other")
    with pytest.raises(GitError, match="rejected"):
        await git(clone, "push", "-q", "origin", "HEAD:fix")
    await git(clone, "push", "-q", "--force", "origin", "HEAD:fix")
    (row,) = await out.rows(agent)
    assert (row.id, row.title) == (first.id, "Other")
    await out.messages(agent, 3)
    # The same commit again is no push.
    assert "up-to-date" in await git(clone, "push", "origin", "HEAD:fix")
    await out.messages(agent, 3)


async def test_a_large_push_works(out: Git) -> None:
    """Above 1 MiB, git sends an empty request first, and then no length."""
    agent = await out.agent()
    clone = await (await out.program(agent)).clone(agent)
    await commit(clone, "big.bin", os.urandom(3 * MIB))
    await git(clone, "push", "-q", "origin", "HEAD:big")
    assert len(await out.rows(agent)) == 1


# ------------------------------------------------------- refused pushes


@pytest.mark.parametrize(
    ("refs", "text"),
    [
        (["HEAD:main"], "only the agent changes main"),
        (["HEAD:Main"], "only the agent changes main"),
        (["HEAD:refs/tags/v1"], "takes no tag"),
        (["HEAD:refs/proposals/x"], "takes no tag"),
        (["HEAD:refs/for/x"], "takes no tag"),
        (["HEAD:a", "HEAD:b"], "one branch at a time"),
        (["HEAD:$(id)"], "a branch name takes"),
        (["HEAD:a;b"], "a branch name takes"),
    ],
)
async def test_a_push_of_something_else_is_refused(
    out: Git, refs: list[str], text: str
) -> None:
    agent = await out.agent()
    clone = await (await out.program(agent)).clone(agent)
    before = await git(out.mirror_dir(agent), "for-each-ref")
    await commit(clone, "c.txt")
    with pytest.raises(GitError, match=text):
        await git(clone, "push", "origin", *refs)
    assert await out.rows(agent) == []
    assert await git(out.mirror_dir(agent), "for-each-ref") == before
    await out.messages(agent, 0)


async def test_a_delete_is_refused(out: Git) -> None:
    agent = await out.agent()
    program = await out.program(agent)
    clone = await program.clone(agent)
    change = await commit(clone, "c.txt")
    await git(clone, "push", "-q", "origin", "HEAD:fix")
    with pytest.raises(GitError):
        await git(clone, "push", "origin", ":fix")
    # The client stops by itself when the server does not offer deletes.
    said = await program.raw_push(agent, f"{change} {ZERO} refs/heads/fix", pack=b"")
    assert "ng refs/heads/fix hagent deletes no branch" in said
    (row,) = await out.rows(agent)
    assert row.state == "open"


async def test_raw_command_lists(out: Git) -> None:
    """What the git client does not send."""
    agent = await out.agent()
    program = await out.program(agent)
    clone = await program.clone(agent)
    main = await git(clone, "rev-parse", "HEAD")
    new = await commit(clone, "c.txt")
    pack = await _pack(clone, new)
    fix = f"{ZERO} {new} refs/heads/fix"
    for commands, text in (
        ([fix, f"{ZERO} {new} refs/heads/b"], "one branch at a time"),
        ([f"{main} {new} refs/heads/main"], "only the agent changes main"),
        ([f"{ZERO} {new} refs/heads/../../x"], "a branch name takes"),
        ([f"{ZERO} {new} refs/heads/a\x1b[2Jb"], "a branch name takes"),
        ([f"{ZERO} {new} HEAD"], "takes no tag"),
        ([f"{main} {new} refs/heads/fix"], "the branch moved"),
        ([f"shallow {main}", fix], "--unshallow"),
        (["push-cert"], "is not valid"),
        ([f"{ZERO}{'0' * 24} {new}{'0' * 24} refs/heads/fix"], "SHA-1"),
    ):
        said = await program.raw_push(agent, *commands, pack=pack)
        assert text in said, (commands, said)
        assert "\x1b" not in said
    # A pack that is not complete, or not a pack.
    for bad in (
        pack[:-30],
        pack[:40] + b"\xff\xff\xff" + pack[43:],
        pack + b"more",
        b"PACK",
        b"",
        b"PACK" + struct.pack(">II", 2, 0) + hashlib.sha1(b"").digest(),  # noqa: S324
    ):
        assert "ng refs/heads/fix" in await program.raw_push(agent, fix, pack=bad)
    for body in (b"", b"zzzz", b"0003", b"0010abc", b"-001", b"ffff" + b"x" * 90):
        response = await program.raw(agent.id, "git-receive-pack", body)
        assert response.status == 400, body
    assert await out.rows(agent) == []
    assert await git(out.store(agent, program.access), "for-each-ref") == ""
    # The same list with a good pack works, so the refusals have their own reason.
    assert "ok refs/heads/fix" in await program.raw_push(agent, fix, pack=pack)


async def test_an_invalid_object_is_refused(out: Git) -> None:
    """A tree with the name ``.git``: fsck stops it."""
    agent = await out.agent()
    program = await out.program(agent)
    clone = await program.clone(agent)
    blob = await git(clone, "hash-object", "-w", "--stdin", data=b"x")
    raw = b"100644 .git\0" + bytes.fromhex(blob)
    tree = await git(
        clone, "hash-object", "-w", "-t", "tree", "--literally", "--stdin", data=raw
    )
    bad = await git(clone, "commit-tree", tree, "-p", "HEAD", "-m", "x")
    with pytest.raises(GitError, match="not valid"):
        await git(clone, "push", "origin", f"{bad}:refs/heads/fix")
    assert await out.rows(agent) == []


async def test_a_bomb_does_not_use_the_memory(out: Git) -> None:
    """A small delta that makes a very large blob."""
    agent = await out.agent()
    program = await out.program(agent)
    bare = await asyncio.to_thread(delta_bomb, out.root / "bomb.git", size=1536 * MIB)
    (pack,) = (bare / "objects" / "pack").glob("*.pack")
    data = await asyncio.to_thread(pack.read_bytes)
    said = await program.raw_push(agent, f"{ZERO} {'1' * 40} refs/heads/fix", pack=data)
    assert "ng refs/heads/fix" in said
    assert await out.rows(agent) == []


async def test_the_limits_of_a_push(out: Git) -> None:
    agent = await out.agent()
    program = await out.program(agent)
    clone = await program.clone(agent)
    await commit(clone, "c.txt", os.urandom(200_000))
    _limit(out, body_bytes=100_000)
    with pytest.raises(GitError, match="413"):
        await git(clone, "push", "origin", "HEAD:fix")
    _limit(out, objects=1)
    with pytest.raises(GitError, match="objects"):
        await git(clone, "push", "origin", "HEAD:fix")
    _limit(out, store_bytes=100_000)
    with pytest.raises(GitError, match="too much disk space"):
        await git(clone, "push", "origin", "HEAD:fix")
    _limit(out, agent_bytes=100_000)
    with pytest.raises(GitError, match="too much disk space"):
        await git(clone, "push", "origin", "HEAD:fix")
    _limit(out, open_of_access=1)
    await git(clone, "push", "-q", "origin", "HEAD:one")
    with pytest.raises(GitError, match="1 open proposals, the limit"):
        await git(clone, "push", "origin", "HEAD:two")
    # An update of the open one is no new proposal.
    await commit(clone, "d.txt")
    await git(clone, "push", "-q", "origin", "HEAD:one")
    # A new access does not help against the limit of the agent.
    _limit(out, open_of_agent=1)
    other = await (await out.program(agent)).clone(agent)
    await commit(other, "e.txt")
    with pytest.raises(GitError, match="too many open proposals"):
        await git(other, "push", "origin", "HEAD:one")
    assert len(await out.rows(agent)) == 1


async def test_an_unpacked_body_counts(out: Git) -> None:
    """A small gzip body with 20 MiB of zeros."""
    agent = await out.agent()
    program = await out.program(agent)
    _limit(out, body_bytes=MIB)
    body = gzip.compress(_start() + bytes(20 * MIB))
    assert len(body) < MIB
    response = await program.raw(
        agent.id, "git-receive-pack", body, Content_Encoding="gzip"
    )
    assert response.status == 413
    assert list(out.proposals.work.iterdir()) == []


async def test_a_push_to_an_agent_that_is_off(out: Git) -> None:
    agent = await out.agent()
    clone = await (await out.program(agent)).clone(agent)
    await commit(clone, "c.txt")
    await out.env.db("UPDATE agents SET enabled = 0 WHERE id = ?", agent.id)
    with pytest.raises(GitError, match="the agent is turned off"):
        await git(clone, "push", "origin", "HEAD:fix")
    assert await out.rows(agent) == []


# ------------------------------------------------------- the access


async def test_the_sign_in(out: Git) -> None:
    agent = await out.agent()
    program = await out.program(agent)
    wrong = replace(program, value="hgp_wrong")
    path = "info/refs?service=git-upload-pack"
    v2: dict[str, Any] = {"Git_Protocol": "version=2"}
    assert (await program.raw(agent.id, path, **v2)).status == 200
    for service in ("git-upload-pack", "git-receive-pack"):
        response = await wrong.raw(agent.id, f"info/refs?service={service}")
        assert response.status == 401
        assert response.headers["WWW-Authenticate"] == 'Basic realm="hagent"'
        assert (await wrong.raw(agent.id, service, b"0000")).status == 401
    assert (await program.raw(agent.id, path, Authorization="")).status == 401
    # A page of another origin, and a client with the old protocol.
    evil = await program.raw(agent.id, path, Origin="https://evil.example", **v2)
    assert evil.status == 403
    assert (await program.raw(agent.id, path)).status == 400
    assert (await program.raw(agent.id, "info/refs")).status == 403


async def test_the_token_of_a_sign_in(out: Git) -> None:
    """The access token of OAuth is a password too."""
    agent = await out.agent()
    tokens = await out.accesses.connect(
        Person("p1", "Kim"),
        "Coder",
        client_id="https://vendor.example/client.json",
        agents=[agent.id],
        permissions=PERMISSIONS,
        origin=ORIGIN,
    )
    access = tokens.access
    clone = await Program(out, access, tokens.access_token).clone(agent)
    await commit(clone, "c.txt")
    await git(clone, "push", "-q", "origin", "HEAD:fix")
    assert [r.access_id for r in await out.rows(agent)] == [access.id]


async def test_an_agent_outside_the_access(out: Git) -> None:
    """Each route answers as for an agent that does not exist."""
    mine, other = await out.agent(), await out.agent("Kitchen")
    program = await out.program(mine)
    for agent_id in (other.id, "0" * 32):
        for service in ("git-upload-pack", "git-receive-pack"):
            for response in (
                await program.raw(
                    agent_id, f"info/refs?service={service}", Git_Protocol="version=2"
                ),
                await program.raw(agent_id, service, b"0000", Git_Protocol="version=2"),
            ):
                assert response.status == 404
                assert await response.text() == "no such repository\n"
    assert not out.folder(other).exists()
    assert await out.rows(other) == []


async def test_the_permissions(out: Git) -> None:
    agent = await out.agent()
    reader = await out.program(agent, permissions=["message", "read"])
    clone = await reader.clone(agent)
    new = await commit(clone, "c.txt")
    with pytest.raises(GitError, match="403"):
        await git(clone, "push", "origin", "HEAD:fix")
    response = await reader.raw(
        agent.id,
        "git-receive-pack",
        packet(f"{ZERO} {new} refs/heads/fix\0{CAPS}".encode()) + b"0000",
    )
    assert response.status == 403
    assert "no permission 'propose'" in await response.text()
    assert not out.store(agent, reader.access).exists()
    writer = await out.program(agent, permissions=["message", "propose"])
    with pytest.raises(GitError, match="403"):
        await writer.clone(agent)
    v2: dict[str, Any] = {"Git_Protocol": "version=2"}
    assert (await writer.raw(agent.id, "git-upload-pack", b"0000", **v2)).status == 403


async def test_an_ended_access(out: Git) -> None:
    agent = await out.agent()
    program = await out.program(agent)
    clone = await program.clone(agent)
    await commit(clone, "c.txt")
    await git(clone, "push", "-q", "origin", "HEAD:fix")
    await out.messages(agent, 1)
    await out.accesses.end([program.access.id])
    await commit(clone, "d.txt")
    with pytest.raises(GitError):
        await git(clone, "push", "origin", "HEAD:fix")
    with pytest.raises(GitError):
        await git(clone, "fetch", "origin")
    # The proposal stays, with its commits, until the agent decides.
    await out.proposals.tidy()
    (row,) = await out.rows(agent)
    assert row.state == "open"
    async with out.channel(agent) as channel:
        path = f"/proposals/{row.id}"
        assert (await channel.call("GET", f"{path}/bundle"))[0] == 200
        assert (await channel.call("POST", f"{path}/decline", {"note": "no"}))[0] == 200
    await out.proposals.tidy()
    assert not out.store(agent, program.access).exists()
    assert (await out.rows(agent))[0].state == "declined"
    await out.env.h.db.run(
        lambda c: c.execute("UPDATE outside_proposals SET ended_at = 0")
    )
    await out.proposals.tidy()
    (run,) = await out.env.db(
        "SELECT deleted FROM retention_runs WHERE job='proposals'"
    )
    assert json.loads(run[0]) == {"outside_proposals": 1}


async def test_the_end_takes_back_the_message(out: Git) -> None:
    """The agent did not read the message yet. The proposal stays, with no new one."""
    agent = await out.agent()
    program, _clone, row = await _proposed(out, agent)
    await out.messages(agent, 1)
    await out.accesses.end([program.access.id])
    sql = "SELECT status FROM invocations WHERE id = ?"
    for _ in range(200):
        (found,) = await out.env.db(sql, row.notice_id)
        if found["status"] == "cancelled":
            break
        await asyncio.sleep(0.02)
    assert found["status"] == "cancelled"
    await out.restart()
    await out.proposals.tidy()
    await out.proposals.tell_agents()
    count = "SELECT COUNT(*) FROM invocations WHERE agent_id = ? AND source = 'outside'"
    assert (await out.env.db(count, agent.id))[0][0] == 1
    assert (await out.rows(agent))[0].state == "open"


async def test_an_access_that_ends_during_the_push(
    out: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await out.agent()
    program = await out.program(agent)
    clone = await program.clone(agent)
    await commit(clone, "c.txt")
    stores = out.proposals._stores
    assert stores is not None
    receive = stores.receive

    async def ends(*args: Any) -> None:
        await receive(*args)
        await out.accesses.end([program.access.id])

    monkeypatch.setattr(stores, "receive", ends)
    with pytest.raises(GitError, match="ended or changed the access"):
        await git(clone, "push", "origin", "HEAD:fix")
    assert await out.rows(agent) == []
    assert not out.store(agent, program.access).exists()
    await out.messages(agent, 0)


async def test_programs_do_not_see_each_other(out: Git) -> None:
    agent = await out.agent()
    one, two = await out.program(agent), await out.program(agent)
    first, second = await one.clone(agent), await two.clone(agent)
    hidden = await commit(first, "c.txt", "of one")
    await git(first, "push", "-q", "origin", "HEAD:fix")
    assert "fix" not in await git(second, "ls-remote", "origin")
    with pytest.raises(GitError):
        await git(second, "fetch", "origin", hidden)
    refs = await two.raw(agent.id, "info/refs?service=git-receive-pack")
    assert hidden not in await refs.text()
    # The same branch name is another proposal. The first does not change.
    mine = await commit(second, "e.txt", "of two")
    await git(second, "push", "-q", "origin", "HEAD:fix")
    assert {(r.access_id, r.commit) for r in await out.rows(agent)} == {
        (one.access.id, hidden),
        (two.access.id, mine),
    }
    # A push that names a commit of the other program without its objects.
    said = await two.raw_push(
        agent, f"{ZERO} {hidden} refs/heads/steal", pack=await _pack(second, "main~1")
    )
    assert "ng refs/heads/steal" in said
    listed = (await two.tool("list_proposals"))["proposals"]
    assert [p["commit"] for p in listed] == [mine]


async def test_a_program_without_read_learns_nothing(out: Git) -> None:
    agent = await out.agent()
    source = out.source(agent)
    main = await git(source, "rev-parse", "main")
    program = await out.program(agent, permissions=["message", "propose"])
    refs = await program.raw(agent.id, "info/refs?service=git-receive-pack")
    assert main not in await refs.text()
    clone = out.root / "own"
    await git(out.root, "clone", "-q", str(source), str(clone))
    good = await commit(clone, "c.txt")
    fix = f"{ZERO} {{}} refs/heads/fix"
    # A thin list of objects: the answer must not say that main has the rest.
    thin = await _pack(clone, good, f"^{main}")
    answers = {
        await program.raw_push(agent, fix.format(good), pack=thin),
        await program.raw_push(agent, fix.format("1" * 40), pack=thin),
    }
    assert len({a.replace(good, "").replace("1" * 40, "") for a in answers}) == 1
    # In main, an old commit of main, and another history: one answer.
    first = await git(source, "rev-parse", "main~1")
    lone = out.root / "lone"
    lone.mkdir()
    await git(lone, "init", "-q", "-b", "main")
    other = await commit(lone, "z.txt")
    said = {
        await program.raw_push(agent, fix.format(c), pack=await _pack(repo, c))
        for repo, c in ((clone, main), (clone, first), (lone, other))
    }
    assert len(said) == 1
    assert NO_CHANGE in said.pop()
    # The whole history works.
    said_ok = await program.raw_push(
        agent, fix.format(good), pack=await _pack(clone, good)
    )
    assert "ok refs/heads/fix" in said_ok
    assert main not in said_ok
    assert "base" not in json.dumps(await program.tool("list_proposals"))


# ------------------------------------------------------- hidden commits


async def _fetch_by_id(program: Program, agent: Agent, commit_id: str) -> bytes:
    body = (
        packet(b"command=fetch")
        + packet(b"object-format=sha1")
        + b"0001"
        + packet(f"want {commit_id}\n".encode())
        + packet(b"done\n")
        + b"0000"
    )
    response = await program.raw(
        agent.id, "git-upload-pack", body, Git_Protocol="version=2"
    )
    data = b""
    # The app cuts the connection when git ends with an error.
    with contextlib.suppress(aiohttp.ClientPayloadError):
        async for chunk in response.content.iter_any():
            data += chunk
    return data


async def test_a_hidden_commit_of_the_mirror(out: Git) -> None:
    """The mirror keeps a commit that did not fast-forward under a hidden ref."""
    agent = await out.agent()
    program = await out.program(agent)
    clone = await program.clone(agent)
    main = await git(clone, "rev-parse", "HEAD")
    side = out.root / "side"
    await git(out.root, "clone", "-q", str(out.source(agent)), str(side))
    await git(side, "reset", "-q", "--hard", "HEAD~1")
    hidden = await commit(side, "secret.txt", "a key")
    mirror = out.mirror_dir(agent)
    await git(side, "push", "-q", str(mirror), f"HEAD:{INCOMING}")
    assert await git(mirror, "cat-file", "-t", hidden) == "commit"
    assert b"PACK" in await _fetch_by_id(program, agent, main)
    assert b"PACK" not in await _fetch_by_id(program, agent, hidden)
    with pytest.raises(GitError):
        await git(clone, "fetch", "origin", hidden)
    assert "incoming" not in await git(clone, "ls-remote", "origin")
    # A push that names it without its objects does not work either.
    said = await program.raw_push(
        agent, f"{ZERO} {hidden} refs/heads/fix", pack=await _pack(side, main)
    )
    assert "ng refs/heads/fix" in said
    assert await out.rows(agent) == []


async def test_a_new_history_of_main_drops_the_old_one(out: Git) -> None:
    agent = await out.agent()
    program = await out.program(agent)
    clone = await program.clone(agent)
    old = await git(clone, "rev-parse", "HEAD")
    await commit(clone, "c.txt")
    await git(clone, "push", "-q", "origin", "HEAD:fix")
    source = out.source(agent)
    await git(source, "reset", "-q", "--hard", "HEAD~1")
    new = await commit(source, "b.txt", "without the key")
    await out.mirror(agent, again=True)
    (row,) = await out.rows(agent)
    assert row.state == "withdrawn"
    assert not out.store(agent, program.access).exists()
    assert b"PACK" not in await _fetch_by_id(program, agent, old)
    assert b"PACK" in await _fetch_by_id(program, agent, new)
    with pytest.raises(GitError):
        await git(out.folder(agent) / "main.git", "cat-file", "-e", old)
    async with out.channel(agent) as channel:
        assert (await channel.call("GET", f"/proposals/{row.id}/bundle"))[0] == 409
    # A clone of the new history proposes again.
    fresh = await program.clone(agent)
    await commit(fresh, "c.txt")
    await git(fresh, "push", "-q", "origin", "HEAD:fix")
    assert [r.state for r in await out.rows(agent)] == ["open", "withdrawn"]


async def test_a_fetch_sees_a_new_main_at_once(out: Git) -> None:
    agent = await out.agent()
    clone = await (await out.program(agent)).clone(agent)
    source = out.source(agent)
    new = await commit(source, "n.txt")
    await git(source, "push", "-q", str(out.mirror_dir(agent)), "main:main")
    await git(clone, "fetch", "-q", "origin")
    assert await git(clone, "rev-parse", "origin/main") == new


async def test_a_repository_without_a_copy(out: Git) -> None:
    agent = await out.env.machine_agent(name="New")
    program = await out.program(agent)
    path = "info/refs?service=git-upload-pack"
    v2: dict[str, Any] = {"Git_Protocol": "version=2"}
    assert (await program.raw(agent.id, path, **v2)).status == 404
    await out.register(agent)
    response = await program.raw(agent.id, path, **v2)
    assert response.status == 503
    assert "no copy" in await response.text()


async def test_the_open_requests_of_a_program_have_a_limit(out: Git) -> None:
    agent = await out.agent()
    program = await out.program(agent)
    gate = asyncio.Event()

    async def slow() -> AsyncIterator[bytes]:
        # The client sends its headers with the first bytes.
        yield b"00"
        await gate.wait()
        yield b"00"

    async def send() -> int:
        response = await out.api.post(
            f"/git/{agent.id}/{REPO}.git/git-receive-pack",
            data=slow(),
            headers={
                "Authorization": f"Bearer {program.value}",
                "Content-Type": "application/x-git-receive-pack-request",
            },
        )
        return response.status

    tasks = [asyncio.create_task(send()) for _ in range(MAX_OF_CLIENT + 1)]
    done, _ = await asyncio.wait(tasks, timeout=10, return_when=asyncio.FIRST_COMPLETED)
    assert [t.result() for t in done] == [429]
    gate.set()
    assert sorted(await asyncio.gather(*tasks)) == [200] * MAX_OF_CLIENT + [429]


# ------------------------------------------------------- the agent


async def _proposed(out: Git, agent: Agent) -> tuple[Program, Path, Proposal]:
    program = await out.program(agent)
    clone = await program.clone(agent)
    await commit(clone, "c.txt")
    await git(clone, "push", "-q", "origin", "HEAD:fix")
    return program, clone, (await out.rows(agent))[0]


async def test_a_decline(out: Git) -> None:
    agent = await out.agent()
    program, clone, row = await _proposed(out, agent)
    path = f"/proposals/{row.id}/decline"
    async with out.channel(agent) as channel:
        wrong: list[Any] = [{}, {"note": ""}, {"note": 1}, {"note": "x", "y": 1}, []]
        for bad in (*wrong, None):
            assert (await channel.call("POST", path, bad))[0] == 400
        assert (await channel.call("POST", path, {"note": "x" * 2001}))[0] == 400
        status, found = await channel.call("POST", path, {"note": "Use\nthe API"})
        assert (status, found["state"]) == (200, "declined")
        assert (await channel.call("POST", path, {"note": "again"}))[0] == 409
        assert (await channel.call("GET", "/proposals?state=x"))[0] == 400
        status, found = await channel.call("GET", "/proposals?state=all")
        assert [p["note"] for p in found["proposals"]] == ["Use\nthe API"]
    (mine,) = (await program.tool("list_proposals"))["proposals"]
    assert mine["note"] == "Use\nthe API"
    await out.proposals.tidy()
    with pytest.raises(GitError, match="declined this commit: Use the API"):
        await git(clone, "push", "origin", "HEAD:fix")
    await commit(clone, "d.txt")
    await git(clone, "push", "-q", "origin", "HEAD:fix")
    assert [r.state for r in await out.rows(agent)] == ["open", "declined"]


async def test_another_agent_reaches_no_proposal(out: Git) -> None:
    agent, other = await out.agent(), await out.agent("Kitchen")
    _program, _clone, row = await _proposed(out, agent)
    async with out.channel(other) as channel:
        assert (await channel.call("GET", "/proposals"))[1] == {"proposals": []}
        for method, tail in (("GET", ""), ("GET", "/bundle"), ("POST", "/decline")):
            status, body = await channel.call(
                method, f"/proposals/{row.id}{tail}", {"note": "x"}
            )
            assert (status, body["error"]["code"]) == (404, "not_found")
    assert (await out.rows(agent))[0].state == "open"


async def test_a_delete_of_the_agent_or_the_repository(out: Git) -> None:
    agent, other = await out.agent(), await out.agent("Kitchen")
    await _proposed(out, agent)
    await _proposed(out, other)
    await out.env.h.db.run(lambda c: delete_repo(c, agent.id, REPO))
    out.proposals.nudge(agent.id, REPO)
    await out.proposals.tidy()
    assert not out.folder(agent).exists()
    assert (await out.rows(agent))[0].state == "withdrawn"
    await out.env.h.db.run(lambda c: store.delete_agent(c, other.id))
    await out.proposals.tidy()
    assert not out.folder(other).parent.exists()
    assert await out.rows(other) == []


async def test_a_relative_data_folder(
    out: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await out.agent()
    monkeypatch.chdir(out.root)
    await out.proposals.stop()
    await out.proposals.start(
        out.env.h.db, Path("other-data"), out.accesses, out.service
    )
    await _proposed(out, agent)
    assert (out.root / "other-data" / "machine-proposals" / agent.id).is_dir()


# ------------------------------------------------------- restarts


async def test_a_restart_between_the_push_and_the_message(
    out: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await out.agent()
    deliver = out.service.deliver

    async def stops(*_args: Any) -> str:
        raise ConnectionError

    monkeypatch.setattr(out.service, "deliver", stops)
    await _proposed(out, agent)
    await out.messages(agent, 0)
    monkeypatch.setattr(out.service, "deliver", deliver)
    await out.restart()
    await out.messages(agent, 1)
    await out.restart()
    await out.proposals.tidy()
    await out.messages(agent, 1)


async def test_a_restart_after_the_message_before_the_mark(
    out: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await out.agent()

    async def stops(_row: Proposal) -> None:
        """The app stops before the write."""

    monkeypatch.setattr(out.proposals, "_mark", stops)
    _program, _clone, row = await _proposed(out, agent)
    await out.messages(agent, 1)
    assert not (await out.rows(agent))[0].notified
    monkeypatch.undo()
    await out.restart()
    await out.messages(agent, 1)
    assert (await out.rows(agent))[0].notified
    # The retention deletes old rows. The mark still says that the agent knows.
    await out.env.db("DELETE FROM machine_inbox WHERE agent_id = ?", agent.id)
    await out.env.db("DELETE FROM invocations WHERE id = ?", row.notice_id)
    await out.restart()
    await out.messages(agent, 0)


async def test_a_stop_after_git_took_the_push(
    out: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ref moved and the row does not exist: the next start writes it."""
    agent = await out.agent()
    program = await out.program(agent)
    clone = await program.clone(agent)
    change = await commit(clone, "c.txt")

    async def stops(*_args: Any) -> str:
        raise ProposalError("not_ready", "the app stops")

    monkeypatch.setattr(out.proposals, "_take", stops)
    with pytest.raises(GitError, match="503"):
        await git(clone, "push", "origin", "HEAD:fix")
    assert await out.rows(agent) == []
    monkeypatch.undo()
    await out.restart()
    (message,) = await out.messages(agent, 1)
    assert change in message["text"]
    (row,) = await out.rows(agent)
    assert (row.commit, row.state) == (change, "open")


async def test_a_full_inbox_gets_the_message_later(
    out: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await out.agent()
    calls: list[str] = []
    deliver = out.service.deliver

    async def counted(*args: Any, **more: Any) -> str:
        calls.append(more["invocation_id"])
        return await deliver(*args, **more)

    monkeypatch.setattr(out.service, "deliver", counted)
    await out.env.db("UPDATE agents SET enabled = 0 WHERE id = ?", agent.id)
    await out.env.db("UPDATE agents SET enabled = 1 WHERE id = ?", agent.id)
    _program, _clone, row = await _proposed(out, agent)
    await out.messages(agent, 1)
    assert calls == [row.notice_id]
    # From here only the test sends: two passes at a time would race.
    task = out.proposals._teller
    assert task is not None
    task.cancel()
    await asyncio.wait([task])
    # A refused invocation gets a new ID, and one message.
    await out.env.db("DELETE FROM machine_inbox WHERE agent_id = ?", agent.id)
    await out.env.db(
        "UPDATE invocations SET status = 'error' WHERE id = ?", row.notice_id
    )
    await out.env.db("UPDATE outside_proposals SET notified = 0")
    await out.proposals.tell_agents()
    (now,) = await out.rows(agent)
    assert (now.notified, now.notice_id != row.notice_id) == (False, True)
    await out.proposals.tell_agents()
    assert calls == [row.notice_id]
    out.proposals._delays.clear()
    await out.proposals.tell_agents()
    await out.messages(agent, 1)
    assert calls == [row.notice_id, now.notice_id]


# ------------------------------------------------------- the page


async def test_the_page_lists_the_proposals_of_all_programs(
    out: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await out.agent()
    one, two = await out.program(agent), await out.program(agent)
    first, second = await one.clone(agent), await two.clone(agent)
    await commit(first, "a.txt", "1", "Old")
    await git(first, "push", "-q", "origin", "HEAD:old")
    await commit(second, "b.txt", "2", "New")
    await git(second, "push", "-q", "origin", "HEAD:new")
    assert [p["title"] for p in await out.proposals.recent()] == ["New", "Old"]
    seen = len(out.events)
    newest = (await out.rows(agent))[0]
    secret = "hagent_pat_" + "x" * 43
    await out.proposals.decline(
        agent.id, newest.id, {"note": "no sk-secret-of-the-app"}
    )
    assert len(out.events) == seen + 1
    # A text from before the app knew the secret.
    await out.env.db(
        "UPDATE outside_proposals SET title = ?, program = ? WHERE id = ?",
        f"T {secret}",
        f"P {secret}",
        newest.id,
    )
    # The end of the access changes nothing here.
    await out.accesses.end([one.access.id, two.access.id])
    found = await out.proposals.recent()
    # The open one is first, though it is older.
    assert [(p["branch"], p["state"]) for p in found] == [
        ("old", "open"),
        ("new", "declined"),
    ]
    assert set(found[1]) == {
        *("id", "program", "user_name", "agent_id", "repository", "branch"),
        *("commit", "title", "state", "note", "created_at", "updated_at"),
    }
    assert found[1]["note"] == "no [redacted]"
    assert secret not in json.dumps(found)
    monkeypatch.setattr("hagent_app.outside.proposals.MAX_RECENT", 1)
    assert [p["branch"] for p in await out.proposals.recent()] == ["old"]


async def test_a_push_and_a_merge_send_an_event(out: Git) -> None:
    agent = await out.agent()
    out.events.clear()
    _program, clone, _row = await _proposed(out, agent)
    assert out.events == ["programs"]
    await git(out.source(agent), "pull", "-q", "--no-rebase", str(clone), "main")
    await out.mirror(agent)
    assert out.events == ["programs", "programs"]
    # No change, no event: else the pages load the list each ten minutes.
    await out.proposals.tidy()
    assert out.events == ["programs", "programs"]


async def test_the_bodies_of_all_programs_have_a_limit(out: Git) -> None:
    """Three accesses upload at a time. The disk has room for two."""
    agent = await out.agent()
    programs = [await out.program(agent) for _ in range(3)]
    clone = await programs[2].clone(agent)
    await commit(clone, "c.txt")
    _limit(out, body_bytes=100_000, bodies_bytes=250_000)
    gate = asyncio.Event()

    async def slow() -> AsyncIterator[bytes]:
        yield _start() + bytes(89_000)
        await gate.wait()

    async def send(program: Program) -> int:
        response = await out.api.post(
            f"/git/{agent.id}/{REPO}.git/git-receive-pack",
            data=slow(),
            headers={
                "Authorization": f"Bearer {program.value}",
                "Content-Type": "application/x-git-receive-pack-request",
            },
        )
        return response.status

    tasks = [asyncio.create_task(send(p)) for p in programs[:2]]
    path = "info/refs?service=git-receive-pack"
    for _ in range(200):
        if (await programs[2].raw(agent.id, path)).status == 503:
            break
        await asyncio.sleep(0.02)
    # git shows the text.
    with pytest.raises(GitError, match="hagent gets many pushes now"):
        await git(clone, "push", "origin", "HEAD:fix")
    refused = await programs[2].raw(agent.id, "git-receive-pack", b"0000")
    assert (refused.status, refused.headers["Retry-After"]) == (503, "60")
    # A fetch needs little room.
    await git(clone, "fetch", "-q", "origin")
    gate.set()
    await asyncio.gather(*tasks)
    await git(clone, "push", "-q", "origin", "HEAD:fix")
    assert len(await out.rows(agent)) == 1


async def test_a_body_stops_at_the_limit_of_all(out: Git) -> None:
    """Two uploads start with room for both, and then grow."""
    agent = await out.agent()
    program = await out.program(agent)
    _limit(out, body_bytes=100_000, bodies_bytes=150_000)
    gate = asyncio.Event()

    async def slow() -> AsyncIterator[bytes]:
        yield _start()
        await gate.wait()
        yield bytes(80_000)
        await asyncio.sleep(0.3)

    async def send() -> int:
        try:
            response = await out.api.post(
                f"/git/{agent.id}/{REPO}.git/git-receive-pack",
                data=slow(),
                headers={
                    "Authorization": f"Bearer {program.value}",
                    "Content-Type": "application/x-git-receive-pack-request",
                },
            )
        except aiohttp.ClientConnectionError:
            return 503
        return response.status

    tasks = [asyncio.create_task(send()) for _ in range(2)]
    await asyncio.sleep(0.2)
    gate.set()
    assert 503 in await asyncio.gather(*tasks)
    # Each body gives its room back.
    path = "info/refs?service=git-receive-pack"
    assert (await program.raw(agent.id, path)).status == 200


# ------------------------------------------------------- faults


@pytest.mark.parametrize(
    "title", ["x" + "\u0301" * 60_000, "\u200b" * 60_000, "y" * 3_000_000]
)
async def test_a_hostile_title_stops_no_other_program(out: Git, title: str) -> None:
    agent = await out.agent()
    # The store of the hostile program comes first.
    first, second = sorted(
        [await out.program(agent), await out.program(agent)],
        key=lambda p: p.access.id,
    )
    bad, good = await first.clone(agent), await second.clone(agent)
    await commit(good, "g.txt")
    await git(good, "push", "-q", "origin", "HEAD:good")
    await commit(bad, "b.txt")
    await git(bad, "commit", "-q", "--amend", "-F", "-", data=title.encode())
    await git(bad, "push", "-q", "origin", "HEAD:bad")
    rows = {r.branch: r for r in await out.rows(agent)}
    assert 0 < len(rows["bad"].title) <= 200
    source = out.source(agent)
    await git(source, "pull", "-q", "--no-rebase", str(good), "main")
    await out.mirror(agent)
    states = {r.branch: r.state for r in await out.rows(agent)}
    assert states == {"bad": "open", "good": "merged"}


async def test_a_broken_store_stops_no_other_program(out: Git) -> None:
    agent = await out.agent()
    first, second = sorted(
        [await out.program(agent), await out.program(agent)],
        key=lambda p: p.access.id,
    )
    for program in (first, second):
        clone = await program.clone(agent)
        await commit(clone, "c.txt", program.access.id)
        await git(clone, "push", "-q", "origin", "HEAD:fix")
    config = out.store(agent, first.access) / "config"
    await asyncio.to_thread(config.write_text, "[broken")
    await git(out.source(agent), "pull", "-q", "--no-rebase", str(clone), "main")
    await out.mirror(agent)
    states = {r.access_id: r.state for r in await out.rows(agent)}
    assert states[second.access.id] == "merged"


async def test_a_kill_leaves_locks(out: Git) -> None:
    """The app died during ``update-ref``."""
    agent = await out.agent()
    program, clone, row = await _proposed(out, agent)
    store_dir, main = out.store(agent, program.access), out.folder(agent) / "main.git"
    await out.proposals.stop()
    for name in ("packed-refs.lock", "refs/heads/fix.lock", "HEAD.lock"):
        (store_dir / name).touch()
    (main / "refs/heads/main.lock").touch()
    await out.start()
    await commit(out.source(agent), "n.txt")
    await out.mirror(agent)
    await git(clone, "fetch", "-q", "origin")
    await commit(clone, "d.txt")
    await git(clone, "push", "-q", "origin", "HEAD:fix")
    async with out.channel(agent) as channel:
        status, _ = await channel.call(
            "POST", f"/proposals/{row.id}/decline", {"note": "n"}
        )
        assert status == 200
    await out.proposals.tidy()
    assert await git(store_dir, "for-each-ref") == ""


@pytest.mark.parametrize("part", ["refs", "objects", "HEAD"])
async def test_a_kill_during_a_delete(out: Git, part: str) -> None:
    """A half of the clean copy, or of a store, is on the disk."""
    agent = await out.agent()
    program, clone, _row = await _proposed(out, agent)
    for path in (out.folder(agent) / "main.git", out.store(agent, program.access)):
        await out.proposals.stop()
        gone = path / part
        await asyncio.to_thread(gone.unlink if part == "HEAD" else _rmtree(gone))
        await out.start()
        await out.proposals.tidy()
        await git(clone, "fetch", "-q", "origin")
        await commit(clone, "c.txt", os.urandom(20))
        await git(clone, "push", "-q", "--force", "origin", "HEAD:fix")
        assert (await out.rows(agent))[0].state == "open"


async def test_an_open_branch_tells_nothing_about_main(out: Git) -> None:
    """With no ``read``: a commit in main and a foreign one do the same."""
    agent = await out.agent()
    source = out.source(agent)
    program = await out.program(agent, permissions=["propose"])
    clone = out.root / "own"
    await git(out.root, "clone", "-q", str(source), str(clone))
    old = await git(clone, "rev-parse", "main~1")
    good = await commit(clone, "c.txt")
    lone = out.root / "lone"
    lone.mkdir()
    await git(lone, "init", "-q", "-b", "main")
    other = await commit(lone, "z.txt")
    ref = "refs/heads/fix"
    said = await program.raw_push(
        agent, f"{ZERO} {good} {ref}", pack=await _pack(clone, good)
    )
    assert "ok " in said
    seen = set()
    for repo, one in ((clone, old), (lone, other)):
        said = await program.raw_push(
            agent, f"{good} {one} {ref}", pack=await _pack(repo, one)
        )
        refs = await program.raw(agent.id, "info/refs?service=git-receive-pack")
        listed = await program.tool("list_proposals")
        seen.add((said, await refs.text(), json.dumps(listed)))
    assert len(seen) == 1
    assert (await out.rows(agent))[0].state == "open"


async def test_an_agent_that_left_the_access(out: Git) -> None:
    agent, other = await out.agent(), await out.agent("Kitchen")
    program = await out.program(agent, other)
    clone = await program.clone(agent)
    await commit(clone, "c.txt")
    await git(clone, "push", "-q", "origin", "HEAD:fix")
    await out.accesses.change(
        program.access.id, agents=[other.id], permissions=PERMISSIONS
    )
    assert await program.tool("list_proposals") == {"proposals": []}


async def test_a_name_that_does_not_exist_leaves_nothing(out: Git) -> None:
    agent = await out.agent()
    program = await out.program(agent)
    for service in ("git-receive-pack", "git-upload-pack"):
        response = await out.api.get(
            f"/git/{agent.id}/invented.git/info/refs?service={service}",
            headers={
                "Authorization": f"Bearer {program.value}",
                "Git-Protocol": "version=2",
            },
        )
        assert response.status == 404
    assert (agent.id, "invented") not in out.proposals._locks


# ------------------------------------------------------- the parser


@pytest.mark.parametrize(
    "name",
    [
        "", "main", "MAIN", "head", "/a", "a/", "a//b", ".a", "a/.b", "a..b", "a.lock",
        "a.lock/b", "-a", "a b", "a~1", "a^", "a:b", "a?", "a*", "a[", "a\\b", "a@{b",
        "@", "a.", "a\nb", "é", "a" * 300,
    ],
)  # fmt: skip
def test_bad_branch_names(name: str) -> None:
    assert branch_problem(name) is not None


def test_good_branch_names() -> None:
    for name in ("fix", "fix/one", "a.b", "a-b_c", "codex/2026-12", "main2"):
        assert branch_problem(name) is None


def test_the_probe_is_no_push(tmp_path: Path) -> None:
    path = tmp_path / "x"
    path.write_bytes(b"0000")
    with path.open("rb") as body:
        assert read_push(body, 10, rule) is None


# ------------------------------------------------------- the security review


async def _until(ready: Callable[[], bool], seconds: float = 5) -> None:
    for _ in range(int(seconds / 0.02)):
        if ready():
            return
        await asyncio.sleep(0.02)
    pytest.fail("it did not come")


async def _large_agent(out: Git) -> Agent:
    """An agent with more data in ``main`` than the buffers of a connection take."""
    agent = await out.agent()
    await commit(out.source(agent), "large", os.urandom(32 * MIB))
    await out.mirror(agent)
    return agent


async def _open_fetch(
    out: Git, program: Program, agent: Agent
) -> aiohttp.ClientResponse:
    """A fetch of ``main`` that nobody reads yet."""
    head = await git(out.source(agent), "rev-parse", "main")
    body = (
        packet(b"command=fetch")
        + b"0001"
        + packet(b"no-progress\n")
        + packet(f"want {head}\n".encode())
        + packet(b"done\n")
        + b"0000"
    )
    response = await program.raw(
        agent.id, "git-upload-pack", body, Git_Protocol="version=2"
    )
    assert response.status == 200
    return response


async def test_the_check_of_a_push_ends_with_its_client(
    out: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The client disconnect kills and reaps the active Git process."""
    agent = await out.agent()
    program = await out.program(agent)
    clone = await program.clone(agent)
    change = await commit(clone, "checked.txt")
    pack = await _pack(clone, change, "^origin/main")
    command = f"{ZERO} {change} refs/heads/checked"
    assert out.proposals.git_seconds(program.access.id) == 0
    stores = out.proposals._stores
    assert stores is not None
    spawn = stores._push_git.spawn
    started: asyncio.Future[asyncio.subprocess.Process] = (
        asyncio.get_running_loop().create_future()
    )

    async def held(
        args: list[str], env: dict[str, str], **options: Any
    ) -> asyncio.subprocess.Process:
        if "receive-pack" not in args:
            return await spawn(args, env, **options)
        # This stand-in stays alive until the real Git runner kills it.
        child = await spawn(
            [sys.executable, "-c", "import signal; signal.pause()"], env, **options
        )
        started.set_result(child)
        return child

    with monkeypatch.context() as patch:
        patch.setattr(stores._push_git, "spawn", held)
        task = asyncio.create_task(program.raw_push(agent, command, pack=pack))
        try:
            async with asyncio.timeout(WAIT_SECONDS):
                child = await asyncio.shield(started)
            assert started.result().returncode is None
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            # This becomes positive after the cancelled push releases its slot.
            await wait_until(lambda: out.proposals.git_seconds(program.access.id) > 0)
            assert child.returncode is not None and child.returncode < 0
            assert GIT_WRITES.active == 0
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if started.done():
                child = started.result()
                if child.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        child.kill()
                    await child.wait()
    clone = await (await out.program(agent)).clone(agent)
    await commit(clone, "c.txt")
    await git(clone, "push", "-q", "origin", "HEAD:fix")


async def test_a_push_that_waits_starts_no_git_without_its_client(
    out: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await out.agent()
    program = await out.program(agent)
    clone = await program.clone(agent)
    change = await commit(clone, "c.txt")
    pack = await _pack(clone, change, "^origin/main")
    stores = out.proposals._stores
    assert stores is not None
    calls: list[str] = []
    real = stores.receive

    async def counted(*args: Any) -> None:
        calls.append("git")
        await real(*args)

    monkeypatch.setattr(stores, "receive", counted)
    async with out.proposals._lock(agent.id, REPO):
        command = f"{ZERO} {change} refs/heads/fix"
        task = asyncio.create_task(program.raw_push(agent, command, pack=pack))
        await asyncio.sleep(0.5)
        task.cancel()
        await asyncio.sleep(0.2)
    # The next holder of the lock comes after the push.
    await out.proposals._refresh(agent.id, REPO)
    assert (calls, await out.rows(agent)) == ([], [])


async def test_the_git_seconds_of_a_program_have_a_limit(out: Git) -> None:
    assert LIMITS.push_seconds == 60
    agent = await out.agent()
    program, clone, _row = await _proposed(out, agent)
    _limit(out, push_hour_seconds=0.001)
    await commit(clone, "d.txt")
    with pytest.raises(GitError, match="used its time for pushes"):
        await git(clone, "push", "origin", "HEAD:fix")
    # Another program has its own time.
    other = await out.program(agent)
    await git(clone, "push", "-q", other.url(agent), "HEAD:fix")
    assert program.access.id != other.access.id


async def test_git_runs_with_a_low_priority(
    out: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[list[str]] = []
    real = fetch.limited

    def seen(command: list[str], limit: int) -> list[str]:
        commands.append(command)
        return real(command, limit)

    monkeypatch.setattr(fetch, "limited", seen)
    await _proposed(out, await out.agent())
    of_stores = [c for c in commands if any("machine-proposals" in a for a in c)]
    assert any("receive-pack" in c for c in of_stores)
    assert any("upload-pack" in c for c in of_stores)
    assert all(c[:3] == ["nice", "-n", "10"] for c in of_stores)


async def test_a_reader_that_stops_gives_its_place_back(
    out: Git, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(git_http, "SLOW_SECONDS", 1.0)
    agent, other = await _large_agent(out), await out.agent("Other")
    first, second = await out.program(agent), await out.program(agent)
    opened = [await _open_fetch(out, p, agent) for p in (first, first, first, second)]

    async def drip(response: aiohttp.ClientResponse) -> None:
        """A little data all the time, so a limit for one write is not enough."""
        while await response.content.read(1024):  # noqa: ASYNC110
            await asyncio.sleep(0.1)

    tasks = [asyncio.create_task(drip(r)) for r in opened]
    try:
        await wait_until(
            lambda: any(
                record.name == git_http.__name__
                and record.getMessage()
                == f"a fetch of a connected program stopped: {TimeoutError}"
                for record in caplog.records
            )
        )
        await (await out.program(other)).clone(other)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for response in opened:
            response.close()


async def test_a_steady_slow_reader_gets_all(
    out: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A proxy reads all the time at twice the smallest speed. It needs more
    than ``SLOW_SECONDS`` in total, so only its speed saves it. A stall of the
    host shorter than ``SLOW_SECONDS`` does not stop it."""
    monkeypatch.setattr(git_http, "SLOW_SECONDS", 4.0)
    monkeypatch.setattr(git_http, "MIN_SPEED", MIB // 4)
    agent = await out.agent()
    await commit(out.source(agent), "large", os.urandom(6 * MIB))
    await out.mirror(agent)
    program = await out.program(agent)
    base = out.api.make_url("/")

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # A small receive buffer: the app waits for this reader, and does not
        # put some MB in the buffers of the connection at once.
        near = socket.socket()
        near.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 64 * 1024)
        near.setblocking(False)
        await asyncio.get_running_loop().sock_connect(near, (base.host, base.port))
        source, sink = await asyncio.open_connection(sock=near, limit=8192)

        async def up() -> None:
            while data := await reader.read(65_536):
                sink.write(data)
            sink.close()

        async def down() -> None:
            due = time.monotonic()
            while data := await source.read(8192):
                writer.write(data)
                await writer.drain()
                # The pace runs from read to read, with 0.5 s to catch up at
                # most. So the time in which git makes the pack earns no burst.
                due = max(due, time.monotonic() - 0.5) + len(data) / (MIB // 2)
                await asyncio.sleep(max(0.0, due - time.monotonic()))
            writer.close()

        await asyncio.gather(up(), down(), return_exceptions=True)

    async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        url = program.url(agent).replace(f":{base.port}/", f":{port}/")
        await git(out.root, "clone", "-q", url, str(out.root / "slow"))


async def test_the_end_of_an_access_frees_its_places(
    out: Git, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(git_http, "SLOW_SECONDS", 2 * WAIT_SECONDS)
    agent, other = await _large_agent(out), await out.agent("Other")
    first, second = await out.program(agent), await out.program(agent)
    opened = [await _open_fetch(out, p, agent) for p in (first, first, first, second)]
    try:
        await out.accesses.end([first.access.id, second.access.id])
        async with asyncio.timeout(WAIT_SECONDS):
            await (await out.program(other)).clone(other)
    finally:
        for response in opened:
            response.close()


@pytest.mark.parametrize("ended", [False, True])
async def test_a_reader_that_stops_at_the_end(
    out: Git, monkeypatch: pytest.MonkeyPatch, ended: bool
) -> None:
    """git is done, and the last bytes wait for the client."""
    monkeypatch.setattr(git_http, "SLOW_SECONDS", 60.0 if ended else 1.0)
    agent, other = await out.agent(), await out.agent("Other")
    first, second = await out.program(agent), await out.program(agent)
    real = web.StreamResponse.write_eof
    release = asyncio.Event()
    waiting: set[int] = set()

    async def stuck(self: web.StreamResponse, data: bytes = b"") -> None:
        request = self._req
        if (
            type(self) is web.StreamResponse
            and request is not None
            and agent.id in request.path
            and not git_http.gone(request)
        ):
            waiting.add(id(request))
            await release.wait()
        await real(self, data)

    monkeypatch.setattr(web.StreamResponse, "write_eof", stuck)
    opened = [await _open_fetch(out, p, agent) for p in (first, first, first, second)]
    try:
        await wait_until(lambda: len(waiting) == len(opened))
        if ended:
            await out.accesses.end([first.access.id, second.access.id])
        async with asyncio.timeout(WAIT_SECONDS):
            await (await out.program(other)).clone(other)
    finally:
        release.set()
        for response in opened:
            response.close()


async def test_a_push_that_waits_for_its_repository_takes_no_place(out: Git) -> None:
    agent, other = await out.agent(), await out.agent("Other")
    clone = await (await out.program(agent)).clone(agent)
    change = await commit(clone, "c.txt")
    pack = await _pack(clone, change, "^origin/main")
    free = await (await out.program(other)).clone(other)
    await commit(free, "c.txt")
    command = f"{ZERO} {change} refs/heads/fix"
    async with asyncio.TaskGroup() as group, out.proposals._lock(agent.id, REPO):
        lock = out.proposals._locks[agent.id, REPO]
        tasks = [
            group.create_task(
                (await out.program(agent)).raw_push(agent, command, pack=pack)
            )
            for _ in range(git_http.MAX_TRANSFERS)
        ]
        await wait_until(
            lambda: len(getattr(lock, "_waiters", None) or ()) == git_http.MAX_TRANSFERS
        )
        async with asyncio.timeout(WAIT_SECONDS):
            await git(free, "push", "-q", "origin", "HEAD:fix")
    for task in tasks:
        assert "ok refs/heads/fix" in task.result()


@pytest.mark.parametrize("change", ["end", "less"])
async def test_a_fetch_stops_when_its_access_changes(out: Git, change: str) -> None:
    agent = await _large_agent(out)
    program = await out.program(agent)
    response = await _open_fetch(out, program, agent)
    if change == "end":
        await out.accesses.end([program.access.id])
    else:
        await out.accesses.change(program.access.id, [agent.id], [PROPOSE])
    got = 0
    with pytest.raises(aiohttp.ClientError):
        while chunk := await response.content.read(MIB):
            got += len(chunk)
    # Only what the buffers of the connection held.
    assert got < 16 * MIB


async def test_a_message_does_not_wait_for_another_repository(out: Git) -> None:
    agent, other = await out.agent(), await out.agent("Other")
    await _proposed(out, agent)
    async with out.proposals._lock(agent.id, REPO):
        out.proposals.accesses_changed()
        await asyncio.sleep(0.2)
        await _proposed(out, other)
        query = "SELECT 1 FROM machine_inbox WHERE agent_id = ?"
        for _ in range(150):
            if found := await out.env.db(query, other.id):
                break
            await asyncio.sleep(0.02)
        assert len(found) == 1


async def test_the_first_look_comes_before_the_first_message(out: Git) -> None:
    """A proposal that the agent merged while the app was off gets no message."""
    agent = await out.agent()
    await out.env.db("UPDATE agents SET enabled = 1 WHERE id = ?", agent.id)
    _program, clone, row = await _proposed(out, agent)
    await out.messages(agent, 1)
    await out.proposals.stop()
    await out.env.db("DELETE FROM machine_inbox")
    await out.env.db("DELETE FROM invocations")
    await out.env.db("UPDATE outside_proposals SET notified = 0")
    await git(clone, "push", "-q", str(out.mirror_dir(agent)), f"{row.commit}:main")
    await out.start()
    for _ in range(250):
        (now,) = await out.rows(agent)
        if now.state == "merged":
            break
        await asyncio.sleep(0.02)
    assert now.state == "merged"
    await out.messages(agent, 0)


async def test_a_refused_push_needs_no_upload(out: Git) -> None:
    """The app reads the command list before the rest, and it stores no rest."""
    agent = await out.agent()
    program = await out.program(agent)
    gate = asyncio.Event()

    async def body(first: bytes) -> AsyncIterator[bytes]:
        yield first
        await gate.wait()

    async def send(first: bytes) -> tuple[int, str]:
        response = await out.api.post(
            f"/git/{agent.id}/{REPO}.git/git-receive-pack",
            data=body(first),
            headers={
                "Authorization": f"Bearer {program.value}",
                "Content-Type": "application/x-git-receive-pack-request",
            },
        )
        return response.status, await response.text()

    async with asyncio.timeout(5):
        status, text = await send(_start("main"))
        assert (status, "only the agent changes main" in text) == (200, True)
        # The try of the sign-in has nothing after it.
        status, text = await send(b"0000" + bytes(1000))
        assert (status, "no command list" in text) == (400, True)
    gate.set()


async def test_a_large_push_to_main_shows_the_reason(out: Git) -> None:
    agent = await out.agent()
    clone = await (await out.program(agent)).clone(agent)
    await commit(clone, "large", os.urandom(6 * MIB))
    with pytest.raises(GitError, match="only the agent changes main"):
        await git(clone, "push", "origin", "HEAD:main")


async def test_a_push_counts_before_its_upload(out: Git) -> None:
    agent = await out.agent()
    program = await out.program(agent)
    _limit(out, body_bytes=100_000)
    response = await program.raw(
        agent.id, "git-receive-pack", _start() + bytes(200_000)
    )
    assert response.status == 413
    assert len(out.service._sent[program.access.id]) == 1
    _limit(out)
    clone = await program.clone(agent)
    await commit(clone, "large", os.urandom(3 * MIB))
    await git(clone, "push", "-q", "origin", "HEAD:fix")
    # git tried the sign-in first. That is no push.
    assert len(out.service._sent[program.access.id]) == 2


async def test_a_program_that_lost_read(out: Git) -> None:
    """Its store needs main, and hagent does not lend it any more."""
    agent = await out.agent()
    program, clone, row = await _proposed(out, agent)
    await out.accesses.change(program.access.id, [agent.id], [PROPOSE])
    await commit(clone, "d.txt")
    for limits in (LIMITS, replace(LIMITS, store_bytes=1)):
        _limit(out, store_bytes=limits.store_bytes)
        for branch in ("fix", "other"):
            with pytest.raises(GitError, match="lost the permission 'read'"):
                await git(clone, "push", "origin", f"HEAD:{branch}")
    _limit(out)
    # The agent still takes the proposal.
    path = await out.proposals.bundle(agent.id, row.id)
    path.unlink()
    # With no open proposal, the program pushes the whole history.
    await out.proposals.decline(agent.id, row.id, {"note": "No"})
    await out.proposals._refresh(agent.id, REPO)
    await git(clone, "push", "-q", "origin", "HEAD:fix")
    assert [r.state for r in await out.rows(agent)] == ["open", "declined"]


async def test_a_program_without_read_gets_room(out: Git) -> None:
    """The old commits of its branch go, and its store stays whole."""
    agent = await out.agent()
    clone = await (await out.program(agent)).clone(agent)
    program = await out.program(agent, permissions=[PROPOSE])
    url = program.url(agent)
    for number in range(3):
        await git(clone, "reset", "-q", "--hard", "origin/main")
        await commit(clone, "large", os.urandom(300_000), f"Try {number}")
        _limit(out, store_bytes=800_000)
        await git(clone, "push", "-q", "-f", url, "HEAD:fix")
    await commit(clone, "small")
    await git(clone, "push", "-q", url, "HEAD:fix")
    await git(out.store(agent, program.access), "rev-list", "--objects", "--all")


async def test_a_branch_with_the_name_of_a_folder_of_git(out: Git) -> None:
    agent = await out.agent()
    clone = await (await out.program(agent)).clone(agent)
    await commit(clone, "c.txt")
    await git(clone, "push", "-q", "origin", "HEAD:tmp_objdir-x/y")
    await out.proposals._refresh(agent.id, REPO)
    (row,) = await out.rows(agent)
    assert (row.branch, row.state) == ("tmp_objdir-x/y", "open")
    # An update needs the ref that the app kept.
    await commit(clone, "d.txt")
    await git(clone, "push", "-q", "origin", "HEAD:tmp_objdir-x/y")


async def test_the_uploads_of_one_access(out: Git) -> None:
    """One access holds only its part, and its end frees it."""
    agent = await out.agent()
    program, other = await out.program(agent), await out.program(agent)
    clone = await other.clone(agent)
    await commit(clone, "c.txt")
    _limit(out, body_bytes=100_000, access_bodies_bytes=100_000, bodies_bytes=200_000)
    gate = asyncio.Event()

    async def body() -> AsyncIterator[bytes]:
        yield _start() + bytes(60_000)
        await gate.wait()

    async def send() -> int:
        response = await out.api.post(
            f"/git/{agent.id}/{REPO}.git/git-receive-pack",
            data=body(),
            headers={
                "Authorization": f"Bearer {program.value}",
                "Content-Type": "application/x-git-receive-pack-request",
            },
        )
        return response.status

    tasks = [asyncio.create_task(send()) for _ in range(2)]
    done, open_ = await asyncio.wait(
        tasks, timeout=5, return_when=asyncio.FIRST_COMPLETED
    )
    assert [t.result() for t in done] == [429]
    await git(clone, "push", "-q", "origin", "HEAD:fix")
    await out.accesses.end([program.access.id])
    async with asyncio.timeout(5):
        assert await asyncio.gather(*open_) == [403]
    gate.set()


async def test_a_push_of_a_merged_commit_says_so(out: Git) -> None:
    agent = await out.agent()
    _program, clone, row = await _proposed(out, agent)
    await git(out.source(agent), "pull", "-q", str(clone), "HEAD")
    await out.mirror(agent)
    answer = await git(clone, "push", "origin", "HEAD:fix")
    assert f"The proposal {row.id} is merged" in answer
    assert "gets a message" not in answer
    assert [r.state for r in await out.rows(agent)] == ["merged"]


async def test_a_declined_commit_does_not_come_under_another_name(out: Git) -> None:
    agent = await out.agent()
    _program, clone, row = await _proposed(out, agent)
    await out.proposals.decline(agent.id, row.id, {"note": "Too large"})
    # A newer proposal of the branch does not hide the declined one.
    await commit(clone, "d.txt")
    await git(clone, "push", "-q", "origin", "HEAD:fix")
    for branch in ("other", "fix"):
        with pytest.raises(GitError, match="declined this commit: Too large"):
            await git(clone, "push", "-f", "origin", f"HEAD~1:refs/heads/{branch}")
    assert [r.state for r in await out.rows(agent)] == ["open", "declined"]
