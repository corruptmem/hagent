"""TASK-241.7: a machine registers a git repository; the app mirrors it
and pushes it.

A local folder stands for the machine (``LocalReader`` of
``test_machine_mirror``). A local bare repository stands for the remote:
the push options allow the ``file`` protocol and skip the public check. No
test reaches a network, a real machine or GitHub.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import store
from hagent_app.agents.definition import AgentDefinition, MachineRepoSettings
from hagent_app.machine.browse import BrowseError, Reader
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.machine.mirror import Mirror
from hagent_app.machine.problems import public_remote_problems
from hagent_app.machine.repos import (
    MachineRepos,
    RepoError,
    channel_error,
    delete_repo,
    key_of,
    put_repo,
)
from hagent_app.repos.git import Git
from hagent_app.repos.push import PushOptions
from hagent_app.repos.remote import PublicRemote, PushSecret, RemoteConfig
from hagent_app.storage import Database
from helpers.agents import definition
from helpers.fake_incus import short_dir
from helpers.wait import WAIT_SECONDS
from test_machine_mirror import LocalReader, commit, git

TOKEN = "ghs_secret_token_of_the_test"
GITHUB = "https://github.com/example-owner/climate-agent"


@dataclass
class Env:
    db: Database
    repos: MachineRepos
    agent_id: str
    machine: Path
    remote: Path
    secrets: list[str] = field(default_factory=list)
    running: bool = True

    @property
    def repo(self) -> Path:
        return self.machine / "srv" / "climate-agent"

    def push_to_local(self, name: str = "climate-agent") -> None:
        """A file remote in place of the GitHub remote of the definition."""
        self.repos._remotes[self.agent_id] = {
            name: RemoteConfig(f"file://{self.remote}")
        }


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    db = await Database.open(tmp_path / "hagent.db")
    data = definition(kind="machine", name="Climate")
    agent = await db.run(
        lambda c: store.create_agent(c, AgentDefinition.from_json(json.dumps(data)))
    )
    machine = tmp_path / "machine"
    repo = machine / "srv" / "climate-agent"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "--initial-branch=main")
    remote = tmp_path / "remote.git"
    remote.mkdir()
    git(remote, "init", "-q", "--bare", "--initial-branch=main")
    box: list[Env] = []

    @asynccontextmanager
    async def connect(agent_id: str) -> AsyncIterator[Reader]:
        assert agent_id == agent.id
        if not box[0].running:
            raise BrowseError("machine_not_running", "the machine does not run")
        yield LocalReader(machine)

    async def secret_for(url: str) -> PushSecret | None:
        box[0].secrets.append(url)
        return PushSecret("token", TOKEN)

    repos = MachineRepos(
        db,
        Mirror(tmp_path / "mirrors"),
        connect,
        secret_for=lambda: secret_for,
        push_options=PushOptions(
            protocols=("file",), public_check=False, base_delay=60.0
        ),
    )
    found = Env(db, repos, agent.id, machine, remote)
    box.append(found)
    try:
        yield found
    finally:
        await repos.stop()
        await db.close()


async def register(env: Env, name: str = "climate-agent", **body: Any) -> Any:
    body.setdefault("path", "/srv/climate-agent")
    return await env.repos.register(env.agent_id, name, body)


# ------------------------------------------------------- registration


async def test_a_registration_is_checked_and_listed(env: Env) -> None:
    commit(env.repo)
    view, new = await register(env)
    assert new
    assert view["name"] == "climate-agent"
    assert view["path"] == "/srv/climate-agent"
    _view, again = await register(env)
    assert not again
    listed = await env.repos.channel_list(env.agent_id)
    assert [r["name"] for r in listed] == ["climate-agent"]


@pytest.mark.parametrize(
    ("name", "body", "message"),
    [
        ("Bad Name", {"path": "/srv/climate-agent"}, "the name"),
        ("x", {"path": "srv/climate-agent"}, "absolute"),
        ("x", {"path": "/srv/../etc"}, "'..'"),
        ("x", {"path": "/srv/climate-agent", "remote": GITHUB}, "only {path}"),
        ("x", {"path": "/srv/none"}, "no_repository"),
        ("x", [], "only {path}"),
    ],
)
async def test_a_bad_registration_is_refused(
    env: Env, name: str, body: Any, message: str
) -> None:
    with pytest.raises(RepoError) as err:
        await env.repos.register(env.agent_id, name, body)
    assert err.value.code == "bad_request"
    assert message in err.value.message
    assert await env.repos.channel_list(env.agent_id) == []


async def test_a_git_file_is_refused(env: Env, tmp_path: Path) -> None:
    commit(env.repo)
    (env.repo / ".git").rename(tmp_path / "elsewhere.git")
    (env.repo / ".git").write_text(f"gitdir: {tmp_path / 'elsewhere.git'}\n")
    with pytest.raises(RepoError) as err:
        await register(env)
    assert err.value.message.startswith("git_file")


async def test_a_machine_has_at_most_16_repositories(env: Env) -> None:
    for number in range(17):
        folder = env.machine / "srv" / f"r{number}"
        folder.mkdir()
        git(folder, "init", "-q", "--initial-branch=main")
    for number in range(16):
        await register(env, f"r{number}", path=f"/srv/r{number}")
    with pytest.raises(RepoError) as err:
        await register(env, "r16", path="/srv/r16")
    assert err.value.code == "too_large"


async def test_a_delete_removes_the_mirror(env: Env) -> None:
    commit(env.repo)
    await register(env)
    await env.repos.idle()
    folder = env.repos.mirror.paths(env.agent_id, "climate-agent").folder
    assert folder.is_dir()
    await env.repos.unregister(env.agent_id, "climate-agent")
    assert not folder.exists()
    with pytest.raises(RepoError) as err:
        await env.repos.unregister(env.agent_id, "climate-agent")
    assert err.value.code == "not_found"


# -------------------------------------------------------- mirror + push


async def test_a_new_commit_reaches_the_mirror_and_the_remote(env: Env) -> None:
    first = commit(env.repo)
    env.push_to_local()
    await register(env)
    await env.repos.idle()
    assert git(env.remote, "rev-parse", "main") == first
    # A new commit: the poll reads it and the pusher sends it.
    second = commit(env.repo, "b.txt", "two")
    await env.repos.poll()
    await env.repos.idle()
    assert git(env.remote, "rev-parse", "main") == second
    [view] = await env.repos.view(env.agent_id)
    assert view["mirror"]["commit"] == second
    assert view["push"]["pushed"] == second
    assert view["push"]["error"] is None
    # The secret never reaches the machine, and the mirror keeps no copy.
    for root in (env.machine, env.repos.mirror.root):
        for folder, _dirs, files in os.walk(root):
            for name in files:
                data = (Path(folder) / name).read_bytes()
                assert TOKEN.encode() not in data, Path(folder) / name


async def test_the_sync_route_is_a_nudge(env: Env) -> None:
    commit(env.repo)
    await register(env)
    await env.repos.idle()
    newer = commit(env.repo, "b.txt", "two")
    assert (await env.repos.ask_sync(env.agent_id, "climate-agent"))["queued"]
    await env.repos.idle()
    assert await env.repos.mirror.head(env.agent_id, "climate-agent") == newer
    with pytest.raises(RepoError):
        await env.repos.ask_sync(env.agent_id, "other")


async def test_a_rewritten_history_is_shown_and_not_pushed(env: Env) -> None:
    commit(env.repo)
    first = commit(env.repo, "b.txt", "two")
    env.push_to_local()
    await register(env)
    await env.repos.idle()
    git(env.repo, "reset", "-q", "--hard", "HEAD~1")
    other = commit(env.repo, "c.txt", "three")
    await env.repos.poll()
    await env.repos.idle()
    [view] = await env.repos.view(env.agent_id)
    assert view["mirror"]["diverged"]
    assert view["mirror"]["machine_commit"] == other
    assert git(env.remote, "rev-parse", "main") == first


async def test_a_push_failure_backs_off_and_blocks_nothing(env: Env) -> None:
    commit(env.repo)

    async def broken(_url: str) -> PushSecret | None:
        msg = "no token"
        raise RuntimeError(msg)

    env.repos._secret_for = lambda: broken
    env.push_to_local()
    await register(env)
    await env.repos.idle()
    [view] = await env.repos.view(env.agent_id)
    assert view["mirror"]["commit"] is not None
    assert view["push"]["error"].startswith("push_secret_failed")
    assert view["push"]["retry_at"] is not None
    # The machine still registers and syncs.
    newer = commit(env.repo, "b.txt", "two")
    await env.repos.poll()
    await env.repos.idle()
    assert await env.repos.mirror.head(env.agent_id, "climate-agent") == newer
    assert git(env.remote, "for-each-ref") == ""


async def test_a_sync_failure_waits_for_its_retry_time(env: Env) -> None:
    commit(env.repo)
    await register(env)
    await env.repos.idle()
    (env.repo / ".git" / "HEAD").write_text("ref: refs/heads/dev\n")
    state = await env.repos.sync(env.agent_id, "climate-agent")
    assert state is not None
    assert state.error is not None
    assert state.error.startswith("unsupported_head")
    # Before the retry time: no sync.
    assert await env.repos.sync(env.agent_id, "climate-agent") is None
    # The operator asks for a sync now.
    (env.repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    await env.repos.sync_now(env.agent_id, "climate-agent")
    await env.repos.idle()
    [view] = await env.repos.view(env.agent_id)
    assert view["mirror"]["error"] is None


async def test_a_stopped_machine_is_no_error(env: Env) -> None:
    commit(env.repo)
    await register(env)
    await env.repos.idle()
    env.running = False
    assert await env.repos.sync(env.agent_id, "climate-agent") is None
    [view] = await env.repos.view(env.agent_id)
    assert view["mirror"]["error"] is None


# ------------------------------------------------------ remote and secret


async def test_the_remote_comes_from_the_definition_only(env: Env) -> None:
    commit(env.repo)
    await register(env)
    await env.repos.idle()
    settings = MachineRepoSettings.model_validate(
        {"remote": {"url": GITHUB}}, strict=False
    )
    await env.repos.set_remotes(env.agent_id, {"climate-agent": settings})
    await env.repos.idle()
    # The pusher asked for the secret of the remote of the definition.
    assert env.secrets == [GITHUB]
    [view] = await env.repos.view(env.agent_id)
    assert view["remote"] == {"url": GITHUB, "push": True, "allow_public": False}
    # The channel view shows no remote.
    [channel] = await env.repos.channel_list(env.agent_id)
    assert "remote" not in channel
    assert GITHUB not in json.dumps(channel)
    await env.repos.set_remotes(env.agent_id, {})
    [view] = await env.repos.view(env.agent_id)
    assert view["remote"] is None


async def test_a_remote_that_is_public_is_reported(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repository of the file protocol reads with no credential, so it is
    public. The report ends when the operator makes it private and asks for a
    sync."""
    commit(env.repo)
    env.repos.pusher._options = PushOptions(protocols=("file",))
    env.push_to_local()
    url = f"file://{env.remote}"
    assert await env.repos.public_remotes(env.agent_id) == []
    await register(env)
    await env.repos.idle()
    [found] = await env.repos.public_remotes(env.agent_id)
    assert found == PublicRemote("climate-agent", url, False, None, None)
    [view] = await env.repos.view(env.agent_id)
    assert view["push"]["visibility"] == "public"
    assert git(env.remote, "for-each-ref") == ""

    async def private(_self: Git, _url: str, **_: Any) -> bool:
        return False

    monkeypatch.setattr(Git, "ls_remote", private)
    await env.repos.sync_now(env.agent_id, "climate-agent")
    await env.repos.idle()
    assert await env.repos.public_remotes(env.agent_id) == []
    assert git(env.remote, "for-each-ref") != ""


async def test_a_remote_with_no_push_is_not_reported(env: Env) -> None:
    commit(env.repo)
    env.repos.pusher._options = PushOptions(protocols=("file",))
    env.push_to_local()
    await register(env)
    await env.repos.idle()
    url = f"file://{env.remote}"
    env.repos._remotes[env.agent_id] = {"climate-agent": RemoteConfig(url, push=False)}
    assert await env.repos.public_remotes(env.agent_id) == []
    # ``/repos`` shows no old result either: nothing checks the remote now.
    [view] = await env.repos.view(env.agent_id)
    assert view["push"]["visibility"] is None


def test_the_warning_of_a_public_remote() -> None:
    now = datetime(2026, 12, 31, tzinfo=UTC)
    day = timedelta(days=1)

    def found(allow_public: bool, changed: str | None, warn: str | None) -> list[Any]:
        remote = PublicRemote("climate-agent", GITHUB, allow_public, changed, warn)
        return public_remote_problems([remote], now)

    def at(days: int) -> str:
        return (now - days * day).isoformat()

    # No second confirmation: the warning stays.
    for changed in (None, at(100)):
        [problem] = found(False, changed, None)
        assert "does not push" in problem.message
        assert GITHUB in problem.message
        assert problem.since == changed
    # With it, only a change to public that the remote allowed at that time
    # shows, and for some days.
    [problem] = found(True, at(1), at(1))
    assert "became public" in problem.message
    assert problem.since == at(1)
    assert found(True, at(8), at(8)) == []
    assert found(True, at(1), None) == []
    # The file of the state can hold any text: no failure of the problems.
    for bad in ("yesterday", "2026-12-30T10:00:00", "", 5):
        stored: Any = bad
        assert found(True, stored, stored) == []
        [problem] = found(False, stored, stored)
        assert problem.since is None


def test_the_definition_field_takes_github_remotes_only() -> None:
    repos = {"climate-agent": {"remote": {"url": GITHUB}}}
    agent = AgentDefinition.from_json(
        json.dumps(definition(kind="machine", machine={"repos": repos}))
    )
    assert agent.machine.repos["climate-agent"].remote is not None
    bad = {"climate-agent": {"remote": {"url": "https://example.com/x"}}}
    with pytest.raises(ValueError, match="GitHub"):
        AgentDefinition.from_json(
            json.dumps(definition(kind="machine", machine={"repos": bad}))
        )
    plain = AgentDefinition.from_json(json.dumps(definition(kind="machine")))
    assert "repos" not in plain.to_data()["machine"]


async def test_a_copy_drops_the_remotes(env: Env) -> None:
    repos = {"climate-agent": {"remote": {"url": GITHUB}}}
    data = definition(kind="machine", name="Pushed", machine={"repos": repos})
    agent = await env.db.run(
        lambda c: store.create_agent(c, AgentDefinition.from_json(json.dumps(data)))
    )
    copy = await env.db.run(lambda c: store.copy_agent(c, agent.id, None))
    assert copy.definition.machine.repos == {}
    assert agent.definition.machine.repos


# ---------------------------------------------------------------- channel


async def test_the_channel_routes(env: Env) -> None:
    commit(env.repo)

    async def facts(_agent_id: str) -> dict[str, Any]:
        return {}

    server = ChannelServer(facts, ChannelServices(repos=env.repos))
    async with short_dir() as folder:
        sock = folder / "a.sock"
        await server.open(env.agent_id, sock, None)
        try:
            connector = aiohttp.UnixConnector(path=str(sock))
            async with aiohttp.ClientSession(connector=connector) as session:
                base = "http://hagent/self/repos"
                async with session.put(
                    f"{base}/climate-agent",
                    json={"path": "/srv/climate-agent", "remote": GITHUB},
                ) as response:
                    assert response.status == 400
                async with session.put(
                    f"{base}/climate-agent", json={"path": "/srv/climate-agent"}
                ) as response:
                    assert response.status == 201
                async with session.get(base) as response:
                    body = await response.json()
                    assert [r["name"] for r in body["repos"]] == ["climate-agent"]
                async with session.post(f"{base}/climate-agent/sync") as response:
                    assert response.status == 202
                async with session.get(f"{base}/none") as response:
                    assert response.status == 404
                async with session.get("http://hagent/self") as response:
                    paths = {r["path"] for r in (await response.json())["routes"]}
                    assert "/self/repos/<name>" in paths
                async with session.delete(f"{base}/climate-agent") as response:
                    assert response.status == 204
        finally:
            await server.close_all()
    await env.repos.idle()
    assert await env.repos.channel_list(env.agent_id) == []


async def test_the_maintenance_pass_checks_each_remote(env: Env) -> None:
    commit(env.repo)
    env.push_to_local()
    await register(env)
    await env.repos.idle()
    calls: list[str] = []

    async def counted(key: str) -> None:
        calls.append(key)

    env.repos.pusher.maintain = counted  # type: ignore[method-assign]
    await env.repos.maintain()
    assert calls == [key_of(env.agent_id, "climate-agent")]


# ------------------------------------------------- review findings (fix)


async def _wait_for(check: Any, seconds: float = 10.0) -> None:
    async with asyncio.timeout(seconds):
        while not await check():  # noqa: ASYNC110 - a poll of a test
            await asyncio.sleep(0.01)


@pytest.mark.timeout(20)
async def test_a_nudge_during_a_held_lock_waits_and_syncs_once(env: Env) -> None:
    """Review finding C1: a nudge while the sync lock is held must not spin.
    The event loop keeps running, and exactly one sync runs after the
    release."""
    commit(env.repo)
    await register(env)
    await env.repos.idle()
    syncs: list[str] = []
    real = env.repos._sync

    async def counted(agent_id: str, name: str) -> Any:
        syncs.append(name)
        return await real(agent_id, name)

    env.repos._sync = counted  # type: ignore[method-assign]
    ticks = [0]

    async def ticker() -> None:
        while True:
            ticks[0] += 1
            await asyncio.sleep(0)

    lock = env.repos._sync_lock(key_of(env.agent_id, "climate-agent"))
    await lock.acquire()
    tick_task = asyncio.create_task(ticker())
    try:
        for _ in range(3):
            env.repos.nudge(env.agent_id, "climate-agent")
            assert (await env.repos.ask_sync(env.agent_id, "climate-agent"))["queued"]
        before = ticks[0]
        await asyncio.sleep(0.05)
        assert ticks[0] > before + 5
        assert syncs == []
    finally:
        lock.release()
    await env.repos.idle()
    tick_task.cancel()
    assert syncs == ["climate-agent"]


async def _second_agent(env: Env, name: str) -> str:
    data = definition(kind="machine", name=name)
    agent = await env.db.run(
        lambda c: store.create_agent(c, AgentDefinition.from_json(json.dumps(data)))
    )
    return agent.id


@pytest.mark.timeout(30)
async def test_a_slow_machine_delays_no_other_sync_and_no_maintenance(
    env: Env,
) -> None:
    """Review finding M1: the syncs of a slow machine (two slow
    repositories) do not hold the sync of another agent or the maintenance
    pass of the push."""
    slow = await _second_agent(env, "Slow")
    for name in ("one", "two"):
        await env.db.run(
            functools.partial(
                put_repo, agent_id=slow, name=name, path=f"/srv/{name}", now="2026"
            )
        )
    hold = asyncio.Event()
    inside = [0]
    most = [0]
    real_connect = env.repos._connect

    @asynccontextmanager
    async def connect(agent_id: str) -> AsyncIterator[Reader]:
        if agent_id != slow:
            async with real_connect(agent_id) as reader:
                yield reader
            return
        inside[0] += 1
        most[0] = max(most[0], inside[0])
        try:
            await hold.wait()
        finally:
            inside[0] -= 1
        yield LocalReader(env.machine)

    env.repos._connect = connect
    calls: list[str] = []

    async def counted(key: str) -> None:
        calls.append(key)

    env.repos.pusher.maintain = counted  # type: ignore[method-assign]
    env.repos._poll_seconds = 0.02
    env.repos._maintain_seconds = 0.02
    first = commit(env.repo)
    await env.db.run(
        lambda c: put_repo(
            c, env.agent_id, "climate-agent", "/srv/climate-agent", "2026-12-13"
        )
    )
    env.push_to_local()
    task = asyncio.create_task(env.repos.run())
    try:

        async def mirrored() -> bool:
            head = await env.repos.mirror.head(env.agent_id, "climate-agent")
            return head == first and inside[0] == 1

        await _wait_for(mirrored)

        async def maintained() -> bool:
            return len(calls) >= 3

        await _wait_for(maintained)
        # One sync of the slow agent at a time; the other one waits.
        assert most[0] == 1
        assert inside[0] == 1
    finally:
        task.cancel()
        await asyncio.wait([task])
        hold.set()


async def test_forget_stops_the_syncs_and_leaves_no_folder(env: Env) -> None:
    """Review finding L1: a delete of the agent cancels its running sync,
    and the sync does not write the folder again."""
    commit(env.repo)
    await register(env)
    await env.repos.idle()
    folder = env.repos.mirror.root / env.agent_id
    assert folder.is_dir()
    started = asyncio.Event()

    @asynccontextmanager
    async def connect(_agent_id: str) -> AsyncIterator[Reader]:
        started.set()
        await asyncio.Event().wait()
        yield LocalReader(env.machine)  # never reached

    env.repos._connect = connect
    commit(env.repo, "b.txt", "two")
    env.repos.nudge(env.agent_id, "climate-agent")
    await started.wait()
    await env.db.run(lambda c: delete_repo(c, env.agent_id, "climate-agent"))
    await env.repos.forget(env.agent_id)
    assert not folder.exists()
    key = key_of(env.agent_id, "climate-agent")
    for table in (
        env.repos._tasks,
        env.repos._sync_locks,
        env.repos._ref_locks,
    ):
        assert key not in table
    await env.repos.idle()
    assert not folder.exists()


async def test_the_sweep_removes_folders_without_a_registration(env: Env) -> None:
    commit(env.repo)
    await register(env)
    await env.repos.idle()
    root = env.repos.mirror.root
    ghost = root / "ghost-agent" / "old"
    ghost.mkdir(parents=True)
    (ghost / "mirror.json").write_text("{}")
    other = root / env.agent_id / "gone"
    other.mkdir()
    await env.repos.sweep()
    assert not (root / "ghost-agent").exists()
    assert not other.exists()
    assert (root / env.agent_id / "climate-agent" / "mirror.git").is_dir()


async def test_the_machine_sees_a_fixed_error_text(env: Env) -> None:
    """Review finding L3: the stderr of git stays out of the channel view."""
    commit(env.repo)
    await register(env)
    await env.repos.idle()
    stderr = "git_failed: fatal: /data/machine-repos/x/quarantine.git: bad object"
    mirror = env.repos.mirror
    state = mirror.state(env.agent_id, "climate-agent")
    mirror.save(env.agent_id, "climate-agent", state.but(error=stderr))
    view = await env.repos.channel_get(env.agent_id, "climate-agent")
    assert view["error"] == "git_failed: git refused the copied objects"
    [management] = await env.repos.view(env.agent_id)
    assert management["mirror"]["error"] == stderr
    assert channel_error("odd text /data/x") == "failed: the sync failed"
    assert channel_error(None) is None


async def test_unregister_releases_state(env: Env) -> None:
    repos = env.repos
    for number in range(100):
        with pytest.raises(RepoError):
            await repos.unregister(env.agent_id, f"r{number}")
    assert not repos._sync_locks


async def test_unregister_ends_sync_and_push(env: Env) -> None:
    commit(env.repo)
    env.push_to_local()
    await register(env)
    await env.repos.idle()
    key = key_of(env.agent_id, "climate-agent")
    await env.repos.unregister(env.agent_id, "climate-agent")
    for mapping in (
        env.repos._sync_locks,
        env.repos._ref_locks,
        env.repos._tasks,
        env.repos.pusher._tasks,
        env.repos.pusher._timers,
        env.repos.pusher._busy,
    ):
        assert key not in mapping


async def test_register_during_sync(env: Env) -> None:
    commit(env.repo)
    await register(env)
    await env.repos.idle()
    key = key_of(env.agent_id, "climate-agent")
    async with env.repos._sync_lock(key):
        async with asyncio.timeout(WAIT_SECONDS):
            _, new = await register(env)
        assert not new
    await env.repos.idle()
