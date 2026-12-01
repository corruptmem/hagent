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

import asyncio
import json
import shutil
import tomllib
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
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
    POLICY_NOTE,
    ChangeRequestService,
    RequestDecisions,
)
from hagent_app.config import Config
from hagent_app.envs import EnvsComponent
from hagent_app.envs.builder import CURRENT, BuildError, BuildResult, EnvBuilder
from hagent_app.envs.files import EnvFiles, lock_entry, set_lock_hash, template
from hagent_app.envs.packages import (
    MergeError,
    lock_diff,
    lock_problems,
    merge_requirements,
)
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


def _lock(versions: dict[str, str], *, sdist_only: str | None = None) -> bytes:
    parts = ["version = 1\n"]
    for name, version in versions.items():
        if name == "agent":
            parts.append(
                f'\n[[package]]\nname = "{name}"\nversion = "{version}"\n'
                'source = { virtual = "." }\n'
            )
            continue
        parts.append(
            f'\n[[package]]\nname = "{name}"\nversion = "{version}"\n'
            'source = { registry = "https://pypi.org/simple" }\n'
        )
        if name == sdist_only:
            parts.append(f'sdist = {{ url = "https://e.invalid/{name}.tar.gz" }}\n')
        else:
            parts.append(
                f'wheels = [{{ url = "https://e.invalid/{name}.whl", '
                f'hash = "sha256:{"0" * 64}" }}]\n'
            )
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


# --------------------------------------------------------- the lock guard

_HASH = f'hash = "sha256:{"0" * 64}"'


def _entry(name: str, source: str, wheels: str | None = None) -> str:
    if wheels is None:
        wheels = f'[{{ url = "https://e.invalid/{name}.whl", {_HASH} }}]'
    return (
        f'\n[[package]]\nname = "{name}"\nversion = "1.0"\n'
        f"source = {source}\nwheels = {wheels}\n"
    )


def test_the_guard_passes_the_base_lock() -> None:
    # The project, the hagent wheel and the index packages of the template.
    assert lock_problems(template().lock) == []


@pytest.mark.parametrize(
    ("entry", "problem"),
    [
        (
            _entry("evil", '{ git = "https://e.invalid/evil.git?rev=1#abc" }'),
            "evil: the source (git) is not allowed",
        ),
        (
            _entry("evil", '{ url = "https://e.invalid/evil-1.0.whl" }'),
            "evil: the source (url) is not allowed",
        ),
        (
            _entry("evil", '{ path = "/opt/hagent/wheels/evil-1.0.whl" }'),
            "evil: the source (path) is not allowed",
        ),
        (
            _entry("hagent", '{ path = "/opt/hagent/wheels/../x/hagent.whl" }'),
            "hagent: the source (path) is not allowed",
        ),
        (
            _entry("hagent", '{ path = "/tmp/hagent-1.0-py3-none-any.whl" }'),
            "hagent: the source (path) is not allowed",
        ),
        (
            _entry("evil", '{ directory = "/data" }'),
            "evil: the source (directory) is not allowed",
        ),
        (
            _entry("evil", '{ editable = "/data/evil" }'),
            "evil: the source (editable) is not allowed",
        ),
        (
            _entry("evil", '{ registry = "https://evil.invalid/simple" }'),
            "evil: the index 'https://evil.invalid/simple' is not allowed",
        ),
        (
            _entry(
                "rich",
                '{ registry = "https://pypi.org/simple" }',
                '[{ url = "https://e.invalid/rich.whl" }]',
            ),
            "rich: a wheel has no hash",
        ),
    ],
)
def test_the_guard_refuses_each_other_source(entry: str, problem: str) -> None:
    lock = OLD_LOCK + entry.encode()
    assert lock_problems(lock) == [problem]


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
    cutoff = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)
    lock = await builder.lock("a" * 32, files, cutoff)
    assert lock == b"version = 1\n"
    data = json.loads(record.read_text())
    argv = data["argv"]
    assert argv[0] == "lock"
    for option in ("--no-build", "--no-config", "--no-python-downloads"):
        assert option in argv
    assert argv[argv.index("--python") + 1] == str(python)
    assert argv[argv.index("--exclude-newer") + 1] == "2026-11-23T12:00:00Z"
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
        self.next_lock = NEW_LOCK
        self.cutoffs: list[datetime | None] = []
        self.locked: list[EnvFiles] = []
        # Called at the start of each build after the first one.
        self.on_build: Any = None
        # Called at the start of each lock.
        self.on_lock: Any = None

    async def lock(
        self, agent_id: str, files: EnvFiles, exclude_newer: datetime | None = None
    ) -> bytes:
        self.steps.append("lock")
        self.cutoffs.append(exclude_newer)
        self.locked.append(files)
        if self.on_lock is not None:
            await self.on_lock()
        if self.lock_error is not None:
            raise BuildError("lock", self.lock_error)
        return self.next_lock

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
    notices: list[tuple[str, str, str]]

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
    notices: list[tuple[str, str, str]] = []

    async def notify(tag: str, title: str, message: str) -> None:
        notices.append((tag, title, message))

    service.notify = notify
    env_service = envs.service
    assert env_service is not None
    env_service.clock = lambda: NOW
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
                notices,
            )
    finally:
        await app.stop()


def _url(agent: Agent, rest: str = "") -> str:
    return f"/api/agents/{agent.id}/requests{rest}"


NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


async def test_a_package_request_applies_without_approval(rig: Rig) -> None:
    agent = await rig.create()
    first = await rig.stored(agent)
    rig.builder.steps.clear()
    seen: list[dict[str, Any]] = []

    async def at_build() -> None:
        # The lock diff shows before the build starts.
        [row] = (await rig.call("GET", _url(agent)))[1]["requests"]
        _status, data = await rig.call("GET", _url(agent, f"/{row['id']}"))
        seen.append(data)

    rig.builder.on_build = at_build
    request_id = await rig.ask(agent)
    await rig.requests.idle()
    assert rig.builder.steps == ["lock", "build"]
    # uv lock uses only versions of at least 7 days.
    assert rig.builder.cutoffs == [NOW - timedelta(days=7)]
    [during] = seen
    assert during["status"] == "applying"
    # The row holds the earlier requirements and the digest of the new files
    # before the build and the store step (an app stop can come after them).
    assert (during["detail"]["previous"], during["detail"]["revoking"]) == (
        {"rich": None, "numpy": "numpy"},
        False,
    )
    assert {"name": "rich", "version": "13.9.0"} in during["detail"]["lock_diff"][
        "added"
    ]
    _status, data = await rig.call("GET", _url(agent, f"/{request_id}"))
    assert data["status"] == "approved", data
    assert data["note"] == POLICY_NOTE
    assert data["detail"]["previous"] == {"rich": None, "numpy": "numpy"}
    stored = await rig.stored(agent)
    assert stored.lock == NEW_LOCK
    deps = tomllib.loads(stored.pyproject.decode())["project"]["dependencies"]
    assert "rich>=13" in deps
    assert "numpy>=2.1" in deps
    record = await rig.envs.service.store.get(agent.id)  # type: ignore[union-attr]
    assert record is not None
    assert record.built_digest == stored.digest
    assert stored.digest == during["detail"]["digest"]
    assert stored != first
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
    # The operator gets one notice after the change, with the new packages.
    [(tag, title, message)] = rig.notices
    assert tag == request_id
    assert title == "hagent: new packages"
    assert "rich 13.9.0" in message
    # The envs component sees a current build and builds nothing more.
    await rig.envs.idle()
    assert rig.builder.steps == ["lock", "build"]
    # An approval of a package request is refused: it needs none.
    status, data = await rig.call("POST", _url(agent, f"/{request_id}/approve"), {})
    assert status == 409


@pytest.mark.parametrize("step", ["lock", "guard", "build"])
async def test_a_failed_step_rejects_the_request_and_keeps_the_old_files(
    rig: Rig, step: str
) -> None:
    agent = await rig.create()
    first = await rig.stored(agent)
    current = (rig.builder.folder(agent.id) / CURRENT).readlink()
    if step == "lock":
        rig.builder.lock_error = "no solution for rich>=13"
    elif step == "guard":
        rig.builder.next_lock = _lock(
            {"agent": "0.0.0", "rich": "13.9.0"}, sdist_only="rich"
        )
    else:
        rig.builder.build_error = "cannot import rich"
    rig.builder.steps.clear()
    request_id = await rig.ask(agent)
    await rig.requests.idle()
    _status, data = await rig.call("GET", _url(agent, f"/{request_id}"))
    assert data["status"] == "rejected"
    if step == "lock":
        assert data["error"] == "lock: no solution for rich>=13"
        assert rig.builder.steps == ["lock"]
    elif step == "guard":
        assert data["error"] == "guard: rich: no wheel (an sdist needs a build)"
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
    assert rig.notices == []


async def test_a_tool_table_of_the_request_is_dropped(rig: Rig) -> None:
    agent = await rig.create()
    request_id = await rig.ask(
        agent,
        REQUEST + '\n[tool.uv]\nindex-url = "https://evil.invalid/simple"\n',
    )
    await rig.requests.idle()
    _status, data = await rig.call("GET", _url(agent, f"/{request_id}"))
    assert data["status"] == "approved", data
    assert data["detail"]["dropped"] == ["tool"]
    [locked] = rig.builder.locked
    assert b"evil.invalid" not in locked.pyproject
    assert b"evil.invalid" not in (await rig.stored(agent)).pyproject


async def test_the_operator_revokes_an_applied_request(rig: Rig) -> None:
    agent = await rig.create()
    first = await rig.stored(agent)
    request_id = await rig.ask(agent)
    await rig.requests.idle()
    rig.builder.next_lock = first.lock
    status, data = await rig.call(
        "POST", _url(agent, f"/{request_id}/revoke"), {"note": "too big"}
    )
    assert status == 202, data
    assert data["status"] == "applying"
    await rig.requests.idle()
    _status, data = await rig.call("GET", _url(agent, f"/{request_id}"))
    assert data["status"] == "revoked", data
    assert data["note"] == "too big"
    stored = await rig.stored(agent)
    assert stored.pyproject == first.pyproject
    assert await rig.git(agent).blob("env/pyproject.toml") == first.pyproject
    assert [w["status"] for w in rig.waker.decisions] == ["approved", "revoked"]
    status, data = await rig.call("POST", _url(agent, f"/{request_id}/revoke"), {})
    assert status == 409
    assert data["error"]["code"] == "not_revocable"


async def test_a_revoke_is_refused_while_a_later_request_changed_the_same_package(
    rig: Rig,
) -> None:
    agent = await rig.create()
    first_id = await rig.ask(agent)
    await rig.requests.idle()
    second_id = await rig.ask(
        agent, '[[package]]\nname = "rich"\nspecifier = ">=14"\nreason = "newer"\n'
    )
    await rig.requests.idle()
    status, data = await rig.call("POST", _url(agent, f"/{first_id}/revoke"), {})
    assert status == 409
    assert data["error"]["code"] == "not_revocable"
    assert second_id in data["error"]["message"]
    # The later request can go first, then the earlier one.
    rig.builder.next_lock = NEW_LOCK
    status, _data = await rig.call("POST", _url(agent, f"/{second_id}/revoke"), {})
    assert status == 202
    await rig.requests.idle()
    status, _data = await rig.call("POST", _url(agent, f"/{first_id}/revoke"), {})
    assert status == 202
    await rig.requests.idle()
    _status, data = await rig.call("GET", _url(agent, f"/{first_id}"))
    assert data["status"] == "revoked"


async def test_a_failed_revoke_keeps_the_request_applied(rig: Rig) -> None:
    agent = await rig.create()
    request_id = await rig.ask(agent)
    await rig.requests.idle()
    applied = await rig.stored(agent)
    rig.builder.build_error = "cannot import numpy"
    status, _data = await rig.call("POST", _url(agent, f"/{request_id}/revoke"), {})
    assert status == 202
    await rig.requests.idle()
    _status, data = await rig.call("GET", _url(agent, f"/{request_id}"))
    assert data["status"] == "approved"
    assert data["error"] == "revoke failed: check: cannot import numpy"
    assert await rig.stored(agent) == applied


async def test_an_app_stop_during_the_change_rejects_the_request(rig: Rig) -> None:
    agent = await rig.create()
    request_id = await rig.ask(agent)
    await rig.requests.idle()
    await rig.ctx.db.run(
        lambda c: c.execute(
            "UPDATE code_requests SET status = 'applying', detail = '{}' WHERE id = ?",
            (request_id,),
        )
    )
    await rig.requests.scan()
    _status, data = await rig.call("GET", _url(agent, f"/{request_id}"))
    assert data["status"] == "rejected"
    assert data["error"] == INTERRUPTED
    status, data = await rig.call("POST", _url(agent, f"/{request_id}/reject"), {})
    assert status == 409


async def test_a_revoke_is_refused_while_another_request_applies(rig: Rig) -> None:
    agent = await rig.create()
    first_id = await rig.ask(agent)
    await rig.requests.idle()
    entered = asyncio.Event()
    gate = asyncio.Event()

    async def at_lock() -> None:
        entered.set()
        await gate.wait()

    rig.builder.on_lock = at_lock
    second_id = await rig.ask(
        agent, '[[package]]\nname = "rich"\nspecifier = ">=14"\nreason = "newer"\n'
    )
    await entered.wait()
    # The later request is in uv lock: it has no "previous" yet. A revoke now
    # would undo its package after it applied.
    status, data = await rig.call("POST", _url(agent, f"/{first_id}/revoke"), {})
    assert status == 409, data
    assert data["error"]["code"] == "not_revocable"
    assert second_id in data["error"]["message"]
    gate.set()
    await rig.requests.idle()
    _status, data = await rig.call("GET", _url(agent, f"/{second_id}"))
    assert data["status"] == "approved"
    _status, data = await rig.call("GET", _url(agent, f"/{first_id}"))
    assert data["status"] == "approved"


async def test_an_app_stop_after_the_store_step_keeps_the_request_applied(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await rig.create()
    first = await rig.stored(agent)
    entered = asyncio.Event()
    gate = asyncio.Event()
    real_sync = rig.repo.sync
    armed: list[bool] = []

    async def at_build() -> None:
        # The commit of the agent syncs too; block only the sync after the
        # build and the store step.
        armed.append(True)

    async def blocked_sync(agent_id: str) -> Any:
        if armed:
            entered.set()
            await gate.wait()
        return await real_sync(agent_id)

    rig.builder.on_build = at_build

    monkeypatch.setattr(rig.repo, "sync", blocked_sync)
    request_id = await rig.ask(agent)
    await entered.wait()
    # The new files are stored and in force; the decision is not written.
    stored = await rig.stored(agent)
    assert stored != first
    await rig.decisions.close()
    _status, data = await rig.call("GET", _url(agent, f"/{request_id}"))
    assert data["status"] == "applying"
    monkeypatch.setattr(rig.repo, "sync", real_sync)
    # The next start finishes the decision: the change is in force.
    await rig.decisions.interrupted()
    _status, data = await rig.call("GET", _url(agent, f"/{request_id}"))
    assert data["status"] == "approved", data
    assert data["detail"]["previous"] == {"rich": None, "numpy": "numpy"}
    assert await rig.git(agent).blob("env/uv.lock") == NEW_LOCK
    [(tag, title, _message)] = rig.notices
    assert (tag, title) == (request_id, "hagent: new packages")
    # The operator can revoke it.
    rig.builder.next_lock = first.lock
    status, data = await rig.call("POST", _url(agent, f"/{request_id}/revoke"), {})
    assert status == 202, data
    await rig.requests.idle()
    _status, data = await rig.call("GET", _url(agent, f"/{request_id}"))
    assert data["status"] == "revoked", data
    assert (await rig.stored(agent)).pyproject == first.pyproject


async def test_an_app_stop_before_the_store_step_rejects_the_request(
    rig: Rig,
) -> None:
    agent = await rig.create()
    first = await rig.stored(agent)
    entered = asyncio.Event()
    gate = asyncio.Event()

    async def at_build() -> None:
        entered.set()
        await gate.wait()

    rig.builder.on_build = at_build
    request_id = await rig.ask(agent)
    await entered.wait()
    await rig.decisions.close()
    await rig.decisions.interrupted()
    _status, data = await rig.call("GET", _url(agent, f"/{request_id}"))
    assert data["status"] == "rejected"
    assert data["error"] == INTERRUPTED
    assert await rig.stored(agent) == first
    assert rig.notices == []


async def test_an_app_stop_after_the_store_step_of_a_revoke_finishes_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await rig.create()
    first = await rig.stored(agent)
    request_id = await rig.ask(agent)
    await rig.requests.idle()
    rig.builder.next_lock = first.lock
    entered = asyncio.Event()
    gate = asyncio.Event()
    real_sync = rig.repo.sync
    armed: list[bool] = []

    async def at_build() -> None:
        # The commit of the agent syncs too; block only the sync after the
        # build and the store step.
        armed.append(True)

    async def blocked_sync(agent_id: str) -> Any:
        if armed:
            entered.set()
            await gate.wait()
        return await real_sync(agent_id)

    rig.builder.on_build = at_build

    monkeypatch.setattr(rig.repo, "sync", blocked_sync)
    status, _data = await rig.call("POST", _url(agent, f"/{request_id}/revoke"), {})
    assert status == 202
    await entered.wait()
    await rig.decisions.close()
    monkeypatch.setattr(rig.repo, "sync", real_sync)
    await rig.decisions.interrupted()
    _status, data = await rig.call("GET", _url(agent, f"/{request_id}"))
    assert data["status"] == "revoked", data
    assert (await rig.stored(agent)).pyproject == first.pyproject


# ------------------------------------------------------ the client wheel


OLD_HASH = "sha256:" + "1" * 64


async def _old_client(rig: Rig, agent: Agent) -> EnvFiles:
    """Put an older client wheel hash into the approved lock of ``agent``,
    as an approved copy from an earlier app version has. Return the files."""
    base = await rig.stored(agent)
    entry = lock_entry(base.lock.decode())
    assert entry is not None
    old = EnvFiles(
        base.pyproject, set_lock_hash(base.lock.decode(), entry[0], OLD_HASH).encode()
    )
    await rig.ctx.db.run(
        lambda c: c.execute(
            "UPDATE code_envs SET lock = ?, digest = ? WHERE agent_id = ?",
            (old.lock, old.digest, agent.id),
        )
    )
    # The tree holds the old lock too, as after a sync of the earlier app.
    await rig.repo.sync(agent.id)
    assert await rig.git(agent).blob("env/uv.lock") == old.lock
    return old


async def _events(rig: Rig, agent: Agent, kind: str) -> list[dict[str, Any]]:
    rows = await rig.ctx.db.run(
        lambda c: c.execute(
            "SELECT detail FROM code_repo_events WHERE agent_id = ? AND kind = ? "
            "ORDER BY id",
            (agent.id, kind),
        ).fetchall()
    )
    return [json.loads(r[0]) for r in rows]


def _with_rich() -> bytes:
    """The template lock with one more pin, as after a package request."""
    rich = _lock({"rich": "13.9.0"}).removeprefix(b"version = 1\n")
    return template().lock + rich


def _changed_lines(old: bytes, new: bytes) -> list[tuple[str, str]]:
    a, b = old.decode().splitlines(), new.decode().splitlines()
    assert len(a) == len(b)
    return [(x, y) for x, y in zip(a, b, strict=True) if x != y]


async def test_an_older_client_wheel_gets_the_new_hash_and_a_build(rig: Rig) -> None:
    agent = await rig.create()
    target = lock_entry(template().lock.decode())
    assert target is not None
    old = await _old_client(rig, agent)
    rig.builder.steps.clear()
    reloaded: list[str] = []
    rig.envs.service.on_built.append(reloaded.append)  # type: ignore[union-attr]

    # The start scan runs the client update.
    await rig.requests.scan()

    assert rig.builder.steps == ["build"]
    stored = await rig.stored(agent)
    assert stored.pyproject == old.pyproject
    # Only the hash of the hagent wheel entry changes; each other pin stays.
    [(before, after)] = _changed_lines(old.lock, stored.lock)
    assert OLD_HASH in before
    assert target[1] in after
    assert target[0] in after
    assert stored == template()
    record = await rig.envs.service.store.get(agent.id)  # type: ignore[union-attr]
    assert record is not None
    assert record.built_digest == stored.digest
    # The event is an update entry with a change line: the app note.
    [event] = await _events(rig, agent, "client_updated")
    assert event["old_hash"] == OLD_HASH
    assert event["hash"] == target[1]
    assert event["changes"]
    # The worker reloads, and env/ is rendered and committed as operator.
    assert reloaded == [agent.id]
    assert await rig.git(agent).blob("env/uv.lock") == stored.lock
    log = await rig.git(agent).text(
        "log", "-1", "--format=%an", BRANCH_REF, "--", "env/uv.lock"
    )
    assert log.strip() == "operator"
    # No package request: the update needs no approval.
    _status, data = await rig.call("GET", _url(agent))
    assert data["requests"] == []


async def test_a_current_client_wheel_is_not_built_again(rig: Rig) -> None:
    agent = await rig.create()
    first = await rig.stored(agent)
    rig.builder.steps.clear()
    assert await rig.decisions.update_clients() == {agent.id: "current"}
    assert rig.builder.steps == []
    assert await rig.stored(agent) == first
    assert await _events(rig, agent, "client_updated") == []


async def test_a_failed_client_build_keeps_the_old_files(rig: Rig) -> None:
    agent = await rig.create()
    old = await _old_client(rig, agent)
    rig.builder.build_error = "no module hagent"
    assert await rig.decisions.update_clients() == {agent.id: "failed"}
    assert await rig.stored(agent) == old
    [failed] = await _events(rig, agent, "env_build_failed")
    assert failed["digest"] == template().digest
    assert failed["error"] == "no module hagent"
    assert await _events(rig, agent, "client_updated") == []
    # The next start tries again.
    rig.builder.build_error = None
    assert await rig.decisions.update_clients() == {agent.id: "built"}
    assert await rig.stored(agent) == template()


async def test_the_client_update_keeps_a_pending_request(rig: Rig) -> None:
    agent = await rig.create()
    rig.builder.next_lock = _with_rich()
    request_id = await rig.ask(agent)
    await rig.requests.idle()
    await rig.ctx.db.run(
        lambda c: c.execute(
            "UPDATE code_requests SET status = 'pending' WHERE id = ?", (request_id,)
        )
    )
    _status, before = await rig.call("GET", _url(agent, f"/{request_id}"))
    after_request = await rig.stored(agent)
    old = await _old_client(rig, agent)
    rig.builder.steps.clear()
    assert await rig.decisions.update_clients() == {agent.id: "built"}
    _status, after = await rig.call("GET", _url(agent, f"/{request_id}"))
    assert after == before
    # The pins of the applied request stay; only the client hash changes.
    stored = await rig.stored(agent)
    assert stored.pyproject == old.pyproject == after_request.pyproject
    assert b'name = "rich"' in stored.lock
    [(before_line, _after_line)] = _changed_lines(old.lock, stored.lock)
    assert OLD_HASH in before_line


async def test_the_client_update_skips_an_agent_with_an_applying_request(
    rig: Rig,
) -> None:
    agent = await rig.create()
    rig.builder.next_lock = _with_rich()
    request_id = await rig.ask(agent)
    await rig.requests.idle()
    old = await _old_client(rig, agent)
    await rig.ctx.db.run(
        lambda c: c.execute(
            "UPDATE code_requests SET status = 'applying' WHERE id = ?", (request_id,)
        )
    )
    rig.builder.steps.clear()
    assert await rig.decisions.update_clients() == {agent.id: "busy"}
    assert rig.builder.steps == []
    assert await rig.stored(agent) == old
