"""The agent environment: dependency changes and the client wheel
(TASK-66.9.2, TASK-93, TASK-159; design-code-first 8.3).

The tests cover:

- The merge edits only the dependencies of the stored pyproject.toml and
  keeps its [tool.uv] tables.
- ``uv lock`` gets the flags of a build and a clean environment.
- A dependency change locks with the minimum package age, guards the lock,
  builds, and only then stores the new files. No request and no approval
  takes part (TASK-159).
- A failed lock, guard or build keeps the old files and the old
  environment.
- The start brings the client wheel of the app into each environment.
"""

from __future__ import annotations

import json
import shutil
import tomllib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import AgentsComponent
from hagent_app.agents.models import Agent
from hagent_app.app import App, AppContext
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
from hagent_app.envs.requirements import Package
from hagent_app.envs.service import EnvService
from hagent_app.http import HttpServer
from hagent_app.repos import ReposComponent, RepoService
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
            Package("rich", ">=13"),
            Package("numpy", ">=2.1"),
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
            [Package("rich", "")],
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
        (folder / name / "pyvenv.cfg").write_text("version_info = 3.14.0\n")
        (folder / CURRENT).unlink(missing_ok=True)
        (folder / CURRENT).symlink_to(name)
        return BuildResult(name)


@dataclass
class Rig:
    session: aiohttp.ClientSession
    base: str
    ctx: AppContext
    agents: AgentsComponent
    repos: ReposComponent
    envs: EnvsComponent
    builder: PackageBuilder

    @property
    def repo(self) -> RepoService:
        service = self.repos.service
        assert service is not None
        return service

    @property
    def env(self) -> EnvService:
        service = self.envs.service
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

    def git(self, agent: Agent) -> Git:
        return self.repo.git(agent.id)

    async def stored(self, agent: Agent) -> EnvFiles:
        record = await self.env.store.get(agent.id)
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

    async def sync(agent_id: str) -> object:
        service = repos.service
        assert service is not None
        return await service.sync(agent_id)

    envs.sync = sync
    app = App(config, [settings, agents, repos, envs, http])
    ctx = await app.start()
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
                builder,
            )
    finally:
        await app.stop()


NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
WANTED = {"rich": "rich>=13", "numpy": "numpy>=2.1"}


async def test_a_dependency_change_applies_without_a_request(rig: Rig) -> None:
    """TASK-159: the agent edits env/pyproject.toml (``code/guard_apply.py``);
    the app locks, guards, builds and stores the files with no approval."""
    agent = await rig.create()
    first = await rig.stored(agent)
    rig.builder.steps.clear()
    seen: list[dict[str, Any]] = []

    async def on_locked(data: dict[str, Any]) -> None:
        seen.append(data)

    result = await rig.env.apply_requirements(agent.id, WANTED, on_locked)
    assert rig.builder.steps == ["lock", "build"]
    # uv lock uses only versions of at least 7 days.
    assert rig.builder.cutoffs == [NOW - timedelta(days=7)]
    [locked] = seen
    assert locked["previous"] == {"rich": None, "numpy": "numpy"}
    assert {"name": "rich", "version": "13.9.0"} in result["lock_diff"]["added"]
    stored = await rig.stored(agent)
    assert stored.lock == NEW_LOCK
    assert stored.digest == locked["digest"]
    deps = tomllib.loads(stored.pyproject.decode())["project"]["dependencies"]
    assert "rich>=13" in deps
    assert "numpy>=2.1" in deps
    record = await rig.env.store.get(agent.id)
    assert record is not None
    assert record.built_digest == stored.digest
    assert stored != first
    # The repository sync renders env/ and commits it as operator.
    await rig.repo.sync(agent.id)
    git = rig.git(agent)
    assert await git.blob("env/uv.lock") == NEW_LOCK
    log = await git.text("log", "-1", "--format=%an", BRANCH_REF, "--", "env/uv.lock")
    assert log.strip() == "operator"
    # The envs component sees a current build and builds nothing more.
    await rig.envs.idle()
    assert rig.builder.steps == ["lock", "build"]


@pytest.mark.parametrize("step", ["lock", "guard", "build"])
async def test_a_failed_step_keeps_the_old_files(rig: Rig, step: str) -> None:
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
    with pytest.raises(BuildError) as caught:
        await rig.env.apply_requirements(agent.id, {"rich": "rich>=13"})
    error = f"{caught.value.stage}: {caught.value.text}"
    if step == "lock":
        assert error == "lock: no solution for rich>=13"
        assert rig.builder.steps == ["lock"]
    elif step == "guard":
        assert error == "guard: rich: no wheel (an sdist needs a build)"
        assert rig.builder.steps == ["lock"]
    else:
        assert error == "check: cannot import rich"
    assert await rig.stored(agent) == first
    assert (rig.builder.folder(agent.id) / CURRENT).readlink() == current
    assert await rig.git(agent).blob("env/uv.lock") == first.lock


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
    rig.env.on_built.append(reloaded.append)

    # The start runs the client update.
    assert await rig.envs.update_clients([agent.id]) == {agent.id: "built"}

    assert rig.builder.steps == ["build"]
    stored = await rig.stored(agent)
    assert stored.pyproject == old.pyproject
    # Only the hash of the hagent wheel entry changes; each other pin stays.
    [(before, after)] = _changed_lines(old.lock, stored.lock)
    assert OLD_HASH in before
    assert target[1] in after
    assert target[0] in after
    assert stored == template()
    record = await rig.env.store.get(agent.id)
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


async def test_a_current_client_wheel_is_not_built_again(rig: Rig) -> None:
    agent = await rig.create()
    first = await rig.stored(agent)
    rig.builder.steps.clear()
    assert await rig.envs.update_clients([agent.id]) == {agent.id: "current"}
    assert rig.builder.steps == []
    assert await rig.stored(agent) == first
    assert await _events(rig, agent, "client_updated") == []


async def test_a_failed_client_build_keeps_the_old_files(rig: Rig) -> None:
    agent = await rig.create()
    old = await _old_client(rig, agent)
    rig.builder.build_error = "no module hagent"
    assert await rig.envs.update_clients([agent.id]) == {agent.id: "failed"}
    assert await rig.stored(agent) == old
    [failed] = await _events(rig, agent, "env_build_failed")
    assert failed["digest"] == template().digest
    assert failed["error"] == "no module hagent"
    assert await _events(rig, agent, "client_updated") == []
    # The next start tries again.
    rig.builder.build_error = None
    assert await rig.envs.update_clients([agent.id]) == {agent.id: "built"}
    assert await rig.stored(agent) == template()


async def test_the_client_update_keeps_the_pins_of_a_dependency_change(
    rig: Rig,
) -> None:
    agent = await rig.create()
    rig.builder.next_lock = _with_rich()
    await rig.env.apply_requirements(agent.id, {"rich": "rich>=13"})
    after_change = await rig.stored(agent)
    old = await _old_client(rig, agent)
    rig.builder.steps.clear()
    assert await rig.envs.update_clients([agent.id]) == {agent.id: "built"}
    # The pins of the change stay; only the client hash changes.
    stored = await rig.stored(agent)
    assert stored.pyproject == old.pyproject == after_change.pyproject
    assert b'name = "rich"' in stored.lock
    [(before_line, _after_line)] = _changed_lines(old.lock, stored.lock)
    assert OLD_HASH in before_line
