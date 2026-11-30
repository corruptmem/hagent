"""Package requests of code agents (TASK-66.9.2, design-code-first 8.3).

The tests cover:

- The merge edits only the dependencies of the stored pyproject.toml and
  keeps its [tool.uv] tables.
- ``uv lock`` gets the flags of a build and a clean environment.
- No package request installs a package before the operator approves it.
- An approval locks, shows the lock diff before the build, builds, and only
  then stores the new files and renders env/ as ``operator``.
- A failed lock or build rejects the request with the error, and the old
  files and the old environment stay.
- An app stop during the change rejects the request at the next start.
"""

from __future__ import annotations

import json
import shutil
import tomllib
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import AgentsComponent
from hagent_app.agents.models import Agent
from hagent_app.app import App, AppContext
from hagent_app.change_requests.component import RequestsComponent
from hagent_app.change_requests.parse import PackageItem
from hagent_app.change_requests.service import (
    INTERRUPTED,
    ChangeRequestService,
    RequestDecisions,
)
from hagent_app.config import Config
from hagent_app.envs import EnvsComponent
from hagent_app.envs.builder import CURRENT, BuildError, BuildResult, EnvBuilder
from hagent_app.envs.files import EnvFiles, template
from hagent_app.envs.packages import MergeError, lock_diff, merge_requirements
from hagent_app.http import HttpServer
from hagent_app.repos import ReposComponent, RepoService, agent_git
from hagent_app.repos.git import BRANCH_REF, Git
from hagent_app.settings import SettingsComponent
from helpers.agents import definition
from helpers.fake_ha import FakeHA

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

PYTHON = Path("/opt/python/3.14/bin/python3.14")
REQUEST = """\
[[package]]
name = "rich"
specifier = ">=13"
reason = "tables in the log"

[[package]]
name = "numpy"
specifier = ">=2.1"
reason = "a newer numpy"
"""


def _lock(versions: dict[str, str]) -> bytes:
    parts = ["version = 1\n"]
    for name, version in versions.items():
        parts.append(f'\n[[package]]\nname = "{name}"\nversion = "{version}"\n')
    return "".join(parts).encode()


OLD_LOCK = _lock({"agent": "0.0.0", "numpy": "2.0.0", "six": "1.16.0"})
NEW_LOCK = _lock(
    {"agent": "0.0.0", "numpy": "2.1.3", "rich": "13.9.0", "pygments": "2.18.0"}
)


# ------------------------------------------------------------- the merge


def test_the_merge_edits_only_the_dependencies() -> None:
    stored = template().pyproject
    merged = merge_requirements(
        stored,
        [
            PackageItem("rich", ">=13", "r"),
            PackageItem("numpy", ">=2.1", "r"),
        ],
    )
    old = tomllib.loads(stored.decode())
    new = tomllib.loads(merged.decode())
    deps = new["project"]["dependencies"]
    assert deps[-1] == "rich>=13"
    assert "numpy>=2.1" in deps
    assert "numpy" not in deps
    assert len(deps) == len(old["project"]["dependencies"]) + 1
    # The app tables stay as they are.
    assert new["tool"] == old["tool"]
    assert {k: v for k, v in new["project"].items() if k != "dependencies"} == {
        k: v for k, v in old["project"].items() if k != "dependencies"
    }
    # A comment in the array stays.
    assert "# The client library of the app" in merged.decode()


def test_the_merge_refuses_a_file_that_it_cannot_edit() -> None:
    with pytest.raises(MergeError):
        merge_requirements(
            b'[project]\nname = "a"\ndependencies = ["x"]\n',
            [PackageItem("rich", "", "r")],
        )


def test_the_lock_diff() -> None:
    assert lock_diff(OLD_LOCK, NEW_LOCK) == {
        "added": [
            {"name": "pygments", "version": "2.18.0"},
            {"name": "rich", "version": "13.9.0"},
        ],
        "removed": [{"name": "six", "version": "1.16.0"}],
        "changed": [{"name": "numpy", "old": "2.0.0", "new": "2.1.3"}],
    }


# --------------------------------------------------------- the uv flags


async def test_uv_lock_gets_the_flags_of_a_build_and_a_clean_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UV_NO_CACHE", "1")
    monkeypatch.setenv("UV_INDEX_URL", "https://example.invalid/simple")
    monkeypatch.setenv("HA_TOKEN", "secret-token")
    record = tmp_path / "record.json"
    fake = tmp_path / "uv"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        f"json.dump({{'argv': sys.argv[1:], 'env': dict(os.environ)}}, "
        f"open({str(record)!r}, 'w'))\n"
        "project = sys.argv[sys.argv.index('--project') + 1]\n"
        "open(os.path.join(project, 'uv.lock'), 'w').write('version = 1\\n')\n"
    )
    fake.chmod(0o755)
    python = tmp_path / "python3.14"
    python.write_text("")
    builder = EnvBuilder(
        tmp_path / "envs", tmp_path / "cache", python=python, uv=str(fake)
    )
    files = EnvFiles(template().pyproject, OLD_LOCK)
    lock = await builder.lock("a" * 32, files)
    assert lock == b"version = 1\n"
    data = json.loads(record.read_text())
    argv = data["argv"]
    assert argv[0] == "lock"
    for option in ("--no-build", "--no-config", "--no-python-downloads"):
        assert option in argv
    assert argv[argv.index("--python") + 1] == str(python)
    assert argv[argv.index("--cache-dir") + 1] == str(builder.cache)
    env = data["env"]
    assert not [k for k in env if k.startswith("UV_") and k != "UV_PROJECT_ENVIRONMENT"]
    assert "HA_TOKEN" not in env
    assert env["HOME"] == str(builder.root / ".uv-home")
    # The scratch project is gone.
    assert [p.name for p in builder.folder("a" * 32).iterdir()] == []


# -------------------------------------------------------------- the flow


class PackageBuilder(EnvBuilder):
    """A builder with a fake lock and a fake build. It records each step."""

    def __init__(self, root: Path) -> None:
        super().__init__(root / "envs", root / "uv-cache", python=PYTHON, uv="/no/uv")
        self.steps: list[str] = []
        self.builds: list[EnvFiles] = []
        self.lock_error: str | None = None
        self.build_error: str | None = None
        # Called at the start of each build after the first one.
        self.on_build: Any = None

    async def lock(self, agent_id: str, files: EnvFiles) -> bytes:
        self.steps.append("lock")
        if self.lock_error is not None:
            raise BuildError("lock", self.lock_error)
        return NEW_LOCK

    async def build(self, agent_id: str, files: EnvFiles) -> BuildResult:
        self.steps.append("build")
        self.builds.append(files)
        if self.on_build is not None:
            await self.on_build()
        if self.build_error is not None:
            return BuildResult(None, "check", self.build_error)
        name = f"b-{files.digest[:16]}-test"
        folder = self.folder(agent_id)
        (folder / name).mkdir(parents=True, exist_ok=True)
        (folder / CURRENT).unlink(missing_ok=True)
        (folder / CURRENT).symlink_to(name)
        return BuildResult(name)


@dataclass
class FakeWaker:
    decisions: list[dict[str, Any]] = field(default_factory=list)

    async def request_decision(self, agent_id: str, decision: dict[str, Any]) -> None:
        self.decisions.append(dict(decision))


@dataclass
class Rig:
    session: aiohttp.ClientSession
    base: str
    ctx: AppContext
    agents: AgentsComponent
    repos: ReposComponent
    envs: EnvsComponent
    requests: RequestsComponent
    builder: PackageBuilder
    waker: FakeWaker

    @property
    def service(self) -> ChangeRequestService:
        service = self.requests.service
        assert service is not None
        return service

    @property
    def decisions(self) -> RequestDecisions:
        decisions = self.requests.decisions
        assert decisions is not None
        return decisions

    @property
    def repo(self) -> RepoService:
        service = self.repos.service
        assert service is not None
        return service

    async def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        async with self.session.request(method, self.base + path, json=body) as resp:
            return resp.status, await resp.json()

    async def create(self) -> Agent:
        status, data = await self.call("PATCH", "/api/settings", {"code_agents": True})
        assert status == 200, data
        status, data = await self.call(
            "POST", "/api/agents", {"definition": definition(kind="code")}
        )
        assert status == 201, data
        await self.repos.idle()
        await self.envs.idle()
        return await self.agents.service().get(data["id"])

    async def ask(self, agent: Agent, text: str = REQUEST) -> str:
        tree = self.repo.paths(agent.id).tree
        (tree / "requests").mkdir(exist_ok=True)
        (tree / "requests/packages.toml").write_text(text)
        result = await agent_git.commit(
            self.repo, await self.agents.service().get(agent.id), "Ask"
        )
        [entry] = result.requests
        assert entry["status"] == "pending", entry
        return str(entry["id"])

    def git(self, agent: Agent) -> Git:
        return self.repo.git(agent.id)

    async def stored(self, agent: Agent) -> EnvFiles:
        record = await self.envs.service.store.get(agent.id)  # type: ignore[union-attr]
        assert record is not None
        return record.files


@pytest.fixture
async def rig(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Rig]:
    data = tmp_path / "data"
    config = Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=data)
    builder = PackageBuilder(data)
    http = HttpServer(host="127.0.0.1", port=0)
    settings = SettingsComponent(http.events)
    http.add_routes(settings.routes())
    agents = AgentsComponent(http.events, code_agents=settings.code_agents)
    http.add_routes(agents.routes())
    repos = ReposComponent(http.events)
    envs = EnvsComponent(
        http.events, code_agents=settings.code_agents, builder=lambda _ctx: builder
    )
    requests = RequestsComponent(
        http.events,
        code_agents=settings.code_agents,
        agents=agents,
        repos=repos,
        envs=envs,
    )
    http.add_routes(requests.routes())
    app = App(config, [settings, agents, repos, envs, requests, http])
    ctx = await app.start()
    await requests.idle()
    waker = FakeWaker()
    service = requests.service
    assert service is not None
    decisions = requests.decisions
    assert decisions is not None
    decisions.waker = lambda: waker  # type: ignore[assignment,return-value]
    try:
        async with aiohttp.ClientSession() as session:
            yield Rig(
                session,
                f"http://127.0.0.1:{http.port}",
                ctx,
                agents,
                repos,
                envs,
                requests,
                builder,
                waker,
            )
    finally:
        await app.stop()


def _url(agent: Agent, rest: str = "") -> str:
    return f"/api/agents/{agent.id}/requests{rest}"


async def test_an_approved_package_request_locks_builds_and_renders(
    rig: Rig,
) -> None:
    agent = await rig.create()
    first = await rig.stored(agent)
    rig.builder.steps.clear()
    request_id = await rig.ask(agent)
    # Nothing installs before the approval.
    assert rig.builder.steps == []
    assert await rig.stored(agent) == first
    seen: list[dict[str, Any]] = []

    async def at_build() -> None:
        # The lock diff shows before the build starts.
        _status, data = await rig.call("GET", _url(agent, f"/{request_id}"))
        seen.append(data)

    rig.builder.on_build = at_build
    status, data = await rig.call(
        "POST", _url(agent, f"/{request_id}/approve"), {"note": "ok"}
    )
    assert status == 202, data
    assert data["status"] == "applying"
    await rig.decisions.idle()
    assert rig.builder.steps == ["lock", "build"]
    [during] = seen
    assert during["status"] == "applying"
    # The template lock has no rich: the new lock adds it.
    assert {"name": "rich", "version": "13.9.0"} in during["detail"]["lock_diff"][
        "added"
    ]
    _status, data = await rig.call("GET", _url(agent, f"/{request_id}"))
    assert data["status"] == "approved", data
    assert data["note"] == "ok"
    assert {"name": "rich", "version": "13.9.0"} in data["detail"]["lock_diff"]["added"]
    stored = await rig.stored(agent)
    assert stored.lock == NEW_LOCK
    deps = tomllib.loads(stored.pyproject.decode())["project"]["dependencies"]
    assert "rich>=13" in deps
    assert "numpy>=2.1" in deps
    record = await rig.envs.service.store.get(agent.id)  # type: ignore[union-attr]
    assert record is not None
    assert record.built_digest == stored.digest
    # env/ is rendered and committed as operator, then the decision.
    git = rig.git(agent)
    assert await git.blob("env/uv.lock") == NEW_LOCK
    assert await git.blob("env/pyproject.toml") == stored.pyproject
    log = await git.text("log", "--format=%an%x00%s", BRANCH_REF)
    lines = [tuple(line.split("\0")) for line in log.splitlines()]
    assert lines[0] == (
        "operator",
        f"Decide the change request {request_id} (approved)",
    )
    assert lines[1][0] == "operator"
    assert await git.blob("requests/packages.toml") is None
    [wake] = rig.waker.decisions
    assert wake["status"] == "approved"
    assert wake["kind"] == "packages"
    # The envs component sees a current build and builds nothing more.
    await rig.envs.idle()
    assert rig.builder.steps == ["lock", "build"]


@pytest.mark.parametrize("step", ["lock", "build"])
async def test_a_failed_step_rejects_the_request_and_keeps_the_old_files(
    rig: Rig, step: str
) -> None:
    agent = await rig.create()
    first = await rig.stored(agent)
    current = (rig.builder.folder(agent.id) / CURRENT).readlink()
    if step == "lock":
        rig.builder.lock_error = "no solution for rich>=13"
    else:
        rig.builder.build_error = "cannot import rich"
    request_id = await rig.ask(agent)
    rig.builder.steps.clear()
    status, _data = await rig.call("POST", _url(agent, f"/{request_id}/approve"), {})
    assert status == 202
    await rig.decisions.idle()
    _status, data = await rig.call("GET", _url(agent, f"/{request_id}"))
    assert data["status"] == "rejected"
    if step == "lock":
        assert data["error"] == "lock: no solution for rich>=13"
        assert rig.builder.steps == ["lock"]
    else:
        assert data["error"] == "check: cannot import rich"
        assert data["detail"]["lock_diff"]["added"]
    assert await rig.stored(agent) == first
    assert (rig.builder.folder(agent.id) / CURRENT).readlink() == current
    assert await rig.git(agent).blob("env/uv.lock") == first.lock
    [wake] = rig.waker.decisions
    assert wake["status"] == "rejected"
    assert wake["error"] == data["error"]


async def test_an_app_stop_during_the_change_rejects_the_request(rig: Rig) -> None:
    agent = await rig.create()
    request_id = await rig.ask(agent)
    await rig.ctx.db.run(
        lambda c: c.execute(
            "UPDATE code_requests SET status = 'applying' WHERE id = ?",
            (request_id,),
        )
    )
    await rig.requests.scan()
    _status, data = await rig.call("GET", _url(agent, f"/{request_id}"))
    assert data["status"] == "rejected"
    assert data["error"] == INTERRUPTED
    # An applying request cannot be edited or decided again.
    status, data = await rig.call("POST", _url(agent, f"/{request_id}/reject"), {})
    assert status == 409
