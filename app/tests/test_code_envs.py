"""Tests of the Python environment of code agents (task-66.3).

Design-code-first section 8. The builder tests run the real uv offline on
small local wheels (``helpers.envs``). The sandbox tests start real bwrap
sandboxes and skip when bwrap cannot run on the host. No test needs a
package index.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import stat
import subprocess
import threading
import time
import tomllib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import AgentsComponent
from hagent_app.app import App, AppContext
from hagent_app.code.wheel import WHEELS_DIR, wheel_hash, wheel_name
from hagent_app.config import Config
from hagent_app.envs import EnvBuilder, EnvFiles, EnvsComponent, EnvStore, template
from hagent_app.envs.builder import (
    CURRENT,
    PREVIOUS,
    SITE_PACKAGES,
    BuildResult,
    top_level_modules,
)
from hagent_app.envs.check import SandboxImportCheck, check_uid_key
from hagent_app.envs.service import RETRY_MISSING_SECONDS
from hagent_app.http import HttpServer
from hagent_app.repos import ReposComponent
from hagent_app.repos.git import OPERATOR
from hagent_app.repos.render import LOCK, PYPROJECT
from hagent_app.sandbox.launcher import (
    ENV_MOUNT,
    SANDBOX_PATH,
    Limits,
    Runtime,
    bwrap_argv,
    command_for,
)
from hagent_app.sandbox.service import Sandbox, SandboxUids
from hagent_app.settings import SettingsComponent
from hagent_app.storage import Database
from helpers.agents import definition
from helpers.envs import PYTHON, UV, lock, needs_uv, sdist, wheel
from helpers.fake_ha import FakeHA
from helpers.sandbox import host_runtime, open_to_others

AGENT_A = "a" * 32
AGENT_B = "b" * 32


@pytest.fixture
def packages(tmp_path: Path) -> Path:
    folder = tmp_path / "packages"
    folder.mkdir()
    wheel(folder, "demo")
    wheel(folder, "other", files={"other/__init__.py": "Y = 2\n"})
    wheel(folder, "broken", files={"broken/__init__.py": "raise RuntimeError('bad')\n"})
    return folder


def builder(tmp_path: Path, **kwargs: Any) -> EnvBuilder:
    data = tmp_path / "data"
    return EnvBuilder(data / "envs", data / "uv-cache", python=PYTHON, uv=UV, **kwargs)


# ------------------------------------------------------------ the template


def test_template_installs_from_wheels_only() -> None:
    files = template()
    project = tomllib.loads(files.pyproject.decode())
    assert project["project"]["requires-python"] == "==3.14.*"
    assert project["tool"]["uv"]["package"] is False
    wheel_path = f"{WHEELS_DIR}/{wheel_name()}"
    assert project["tool"]["uv"]["sources"] == {"hagent": {"path": wheel_path}}
    deps = files.dependencies()
    for name in ("numpy", "pandas", "polars", "scipy", "pydantic", "pytest", "hagent"):
        assert name in deps
    data = tomllib.loads(files.lock.decode())
    names = set()
    for package in data["package"]:
        names.add(package["name"])
        if package["source"].get("virtual"):
            continue
        if package["name"] == "hagent":
            # The client library: the wheel of the image (task-66.5).
            assert package["source"] == {"path": f"{WHEELS_DIR}/{wheel_name()}"}
            [built] = package["wheels"]
            # After a change of client/: python -m hagent_app.code.wheel --lock
            assert built == {"filename": wheel_name(), "hash": wheel_hash()}
            continue
        tags = [w["url"].rsplit("/", 1)[-1] for w in package.get("wheels", [])]
        usable = [
            t
            for t in tags
            if ("-cp314-" in t or "-abi3-" in t or "-py3-" in t or "-py2.py3-" in t)
            and (t.endswith("-any.whl") or ("manylinux" in t and "x86_64" in t))
        ]
        assert usable, f"{package['name']} has no wheel for CPython 3.14 on x86-64"
    assert not names & {"pip", "uv"}
    assert set(deps) <= names


# ------------------------------------------------------------ the builder


@needs_uv
async def test_build_uses_the_given_python_and_compiles(
    tmp_path: Path, packages: Path
) -> None:
    files = lock(tmp_path, packages, "demo")
    envs = builder(tmp_path)
    result = await envs.build(AGENT_A, files)
    assert result.ok, result.error
    build = envs.current(AGENT_A)
    assert build is not None
    assert build.name == result.build
    config = (build / "pyvenv.cfg").read_text()
    assert "version_info = 3.14." in config
    assert f"home = {PYTHON.parent}" in config
    site = build / SITE_PACKAGES
    assert (site / "demo" / "__init__.py").is_file()
    # The compile step of the builder compiled the environment.
    assert list((site / "demo" / "__pycache__").glob("__init__.cpython-314.pyc"))
    # The sandbox reads the build: the folders are 0755, the cache 0700.
    assert stat.S_IMODE(envs.folder(AGENT_A).stat().st_mode) == 0o755
    assert stat.S_IMODE(envs.cache.stat().st_mode) == 0o700
    # No project folder stays.
    assert sorted(p.name for p in envs.folder(AGENT_A).iterdir()) == sorted(
        [CURRENT, build.name]
    )


@needs_uv
async def test_sdist_only_package_is_refused_and_no_build_code_runs(
    tmp_path: Path, packages: Path
) -> None:
    marker = tmp_path / "MARKER"
    sdist(packages, "evil", marker)
    envs = builder(tmp_path)
    good = await envs.build(AGENT_A, lock(tmp_path, packages, "demo"))
    assert good.ok, good.error
    files = lock(tmp_path, packages, "evil")
    assert b"evil-1.0.tar.gz" in files.lock
    assert not marker.exists()
    result = await envs.build(AGENT_A, files)
    assert not result.ok
    assert result.stage == "sync"
    assert "--no-build" in (result.error or "")
    assert not marker.exists()
    # The old environment stays in force; the new folder is gone.
    current = envs.current(AGENT_A)
    assert current is not None
    assert current.name == good.build
    assert sorted(p.name for p in envs.folder(AGENT_A).iterdir()) == sorted(
        [CURRENT, current.name]
    )


@needs_uv
def test_the_sdist_fixture_runs_build_code_without_no_build(
    tmp_path: Path, packages: Path
) -> None:
    """The control: without --no-build the same uv sync runs the build code,
    so the test above would see it."""
    assert UV is not None
    marker = tmp_path / "MARKER"
    sdist(packages, "evil", marker)
    files = lock(tmp_path, packages, "evil")
    project = tmp_path / "control"
    project.mkdir()
    (project / "pyproject.toml").write_bytes(files.pyproject)
    (project / "uv.lock").write_bytes(files.lock)
    subprocess.run(  # noqa: S603 - a test with fixed arguments
        [
            UV,
            "sync",
            "--frozen",
            "--no-install-project",
            "--offline",
            "--no-config",
            "--python",
            str(PYTHON),
            "--cache-dir",
            str(tmp_path / "c"),
        ],
        cwd=project,
        check=False,
        capture_output=True,
        env={
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(tmp_path),
            "UV_PROJECT_ENVIRONMENT": str(tmp_path / "control-env"),
        },
    )
    assert marker.read_text() == "build code ran"


@needs_uv
async def test_a_failed_import_check_keeps_the_old_environment(
    tmp_path: Path, packages: Path
) -> None:
    calls: list[tuple[str, tuple[str, ...]]] = []

    async def check(agent_id: str, build: Path, modules: tuple[str, ...]) -> str | None:
        calls.append((agent_id, modules))
        return "these modules do not import: broken" if "broken" in modules else None

    envs = builder(tmp_path, check=check)
    good = await envs.build(AGENT_A, lock(tmp_path, packages, "demo"))
    assert good.ok, good.error
    bad = await envs.build(AGENT_A, lock(tmp_path, packages, "demo", "broken"))
    assert bad == BuildResult(None, "check", "these modules do not import: broken")
    assert calls == [(AGENT_A, ("demo",)), (AGENT_A, ("demo", "broken"))]
    current = envs.current(AGENT_A)
    assert current is not None
    assert current.name == good.build
    assert not [p for p in envs.folder(AGENT_A).iterdir() if p.name.startswith(".")]


@needs_uv
async def test_a_failed_lock_keeps_the_old_environment(
    tmp_path: Path, packages: Path
) -> None:
    envs = builder(tmp_path)
    good = await envs.build(AGENT_A, lock(tmp_path, packages, "demo"))
    assert good.ok
    files = lock(tmp_path, packages, "other")
    (packages / "other-1.0-py3-none-any.whl").unlink()
    result = await envs.build(AGENT_A, files)
    assert result.stage == "sync"
    current = envs.current(AGENT_A)
    assert current is not None
    assert current.name == good.build


@needs_uv
async def test_a_new_build_keeps_the_previous_one_for_running_workers(
    tmp_path: Path, packages: Path
) -> None:
    envs = builder(tmp_path)
    first = await envs.build(AGENT_A, lock(tmp_path, packages, "demo"))
    second = await envs.build(AGENT_A, lock(tmp_path, packages, "other"))
    third = await envs.build(AGENT_A, lock(tmp_path, packages, "demo", "other"))
    folder = envs.folder(AGENT_A)
    assert (folder / CURRENT).readlink() == Path(str(third.build))
    assert (folder / PREVIOUS).readlink() == Path(str(second.build))
    assert not (folder / str(first.build)).exists()


@needs_uv
async def test_two_builds_in_quick_succession_keep_a_build_in_use(
    tmp_path: Path, packages: Path
) -> None:
    """TASK-66.3 note N7: the builder keeps each build that a live worker
    uses, also when it is no longer current or previous. The next switch
    removes it when no worker uses it any more."""
    envs = builder(tmp_path)
    used: set[str] = set()
    envs.in_use = lambda agent_id: set(used) if agent_id == AGENT_A else set()
    first = await envs.build(AGENT_A, lock(tmp_path, packages, "demo"))
    used.add(str(first.build))
    await envs.build(AGENT_A, lock(tmp_path, packages, "other"))
    await envs.build(AGENT_A, lock(tmp_path, packages, "demo", "other"))
    folder = envs.folder(AGENT_A)
    assert (folder / str(first.build)).is_dir()
    assert envs.cleanup() == 0
    assert (folder / str(first.build)).is_dir()
    used.clear()
    fourth = await envs.build(AGENT_A, lock(tmp_path, packages, "demo"))
    assert fourth.ok
    assert not (folder / str(first.build)).exists()
    builds = {p.name for p in folder.iterdir() if p.name.startswith("b-")}
    assert len(builds) == 2


async def test_the_import_check_uses_its_own_outer_uid(tmp_path: Path) -> None:
    """RLIMIT_NPROC counts each task of a UID, so the check must not run on
    the UID of the worker of the agent (design-code-first 9.5)."""
    calls: list[dict[str, Any]] = []

    class FakeSandbox:
        status = type("S", (), {"available": True, "reason": None})()

        async def run_scratch(self, agent_id: str, *args: Any, **kwargs: Any) -> Any:
            calls.append({"agent_id": agent_id, **kwargs})
            return {"exit_code": 1, "stdout": "", "stderr": "x"}

    check = SandboxImportCheck(FakeSandbox)  # type: ignore[arg-type]
    await check(AGENT_A, tmp_path, ("demo",))
    assert calls[0]["agent_id"] == AGENT_A
    assert calls[0]["uid_key"] == check_uid_key(AGENT_A)
    assert check_uid_key(AGENT_A) != AGENT_A


def _pth_wheel(packages: Path, marker: Path) -> None:
    """A wheel whose .pth file writes ``marker`` when site.py reads it."""
    wheel(
        packages,
        "evil",
        files={
            "evil/__init__.py": "X = 1\n",
            "evil.pth": (
                f"import pathlib; pathlib.Path({str(marker)!r}).write_text('pth ran')\n"
            ),
        },
    )


@needs_uv
async def test_a_pth_file_does_not_run_in_the_app(
    tmp_path: Path, packages: Path
) -> None:
    """B1: no step of the build starts the interpreter of the build, so the
    import lines of a .pth file do not run as the app."""
    marker = tmp_path / "MARKER"
    _pth_wheel(packages, marker)
    envs = builder(tmp_path)
    result = await envs.build(AGENT_A, lock(tmp_path, packages, "evil"))
    assert result.ok, result.error
    assert not marker.exists()
    build = envs.current(AGENT_A)
    assert build is not None
    site = build / SITE_PACKAGES
    assert (site / "evil.pth").is_file()
    assert list((site / "evil" / "__pycache__").glob("__init__.cpython-314.pyc"))


@needs_uv
async def test_the_pth_fixture_runs_in_the_build_interpreter(
    tmp_path: Path, packages: Path
) -> None:
    """The control: the interpreter of the build runs the .pth file, so the
    test above would see it."""
    marker = tmp_path / "MARKER"
    _pth_wheel(packages, marker)
    envs = builder(tmp_path)
    result = await envs.build(AGENT_A, lock(tmp_path, packages, "evil"))
    assert result.ok, result.error
    build = envs.current(AGENT_A)
    assert build is not None
    proc = await asyncio.create_subprocess_exec(
        build / "bin" / "python", "-c", "pass", env={"PATH": "/usr/bin:/bin"}
    )
    assert await proc.wait() == 0
    assert marker.read_text() == "pth ran"


@needs_uv
async def test_a_file_that_does_not_compile_fails_the_build(
    tmp_path: Path, packages: Path
) -> None:
    wheel(packages, "bad", files={"bad/__init__.py": "def (:\n"})
    envs = builder(tmp_path)
    result = await envs.build(AGENT_A, lock(tmp_path, packages, "bad"))
    assert result.stage == "compile", result.error
    assert envs.current(AGENT_A) is None
    assert list(envs.folder(AGENT_A).iterdir()) == []


@needs_uv
async def test_a_cancel_during_the_switch_keeps_the_new_build(
    tmp_path: Path, packages: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S1: the switch completes in its thread, so the build must stay."""
    envs = builder(tmp_path)
    started = threading.Event()
    release = threading.Event()
    real = envs._switch

    def slow_switch(folder: Path, name: str) -> None:
        started.set()
        release.wait(10)
        real(folder, name)

    monkeypatch.setattr(envs, "_switch", slow_switch)
    task = asyncio.create_task(envs.build(AGENT_A, lock(tmp_path, packages, "demo")))
    assert await asyncio.to_thread(started.wait, 30)
    task.cancel()
    await asyncio.sleep(0.1)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    build = envs.current(AGENT_A)
    assert build is not None
    assert build.is_dir()


@needs_uv
async def test_two_agents_share_cache_files(
    tmp_path: Path, packages: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The variables of the app image must not reach uv (no cache, copies).
    monkeypatch.setenv("UV_NO_CACHE", "1")
    monkeypatch.setenv("UV_LINK_MODE", "copy")
    monkeypatch.setenv("UV_PROJECT_ENVIRONMENT", str(tmp_path / "app-venv"))
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "app-venv"))
    monkeypatch.setenv("UV_PYTHON_PREFERENCE", "only-managed")
    monkeypatch.setenv("UV_COMPILE_BYTECODE", "0")
    files = lock(tmp_path, packages, "demo")
    envs = builder(tmp_path)
    assert (await envs.build(AGENT_A, files)).ok
    assert (await envs.build(AGENT_B, files)).ok
    path_a = envs.current(AGENT_A)
    path_b = envs.current(AGENT_B)
    assert path_a is not None
    assert path_b is not None
    file_a = path_a / SITE_PACKAGES / "demo" / "__init__.py"
    file_b = path_b / SITE_PACKAGES / "demo" / "__init__.py"
    assert file_a.stat().st_ino == file_b.stat().st_ino
    assert file_a.stat().st_nlink >= 3  # the cache and two environments
    assert not (tmp_path / "app-venv").exists()


def test_uv_gets_an_explicit_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UV_NO_CACHE", "1")
    monkeypatch.setenv("UV_INDEX_URL", "https://example.invalid/simple")
    monkeypatch.setenv("HA_TOKEN", "secret-token")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    envs = builder(tmp_path)
    env = envs.uv_env(tmp_path / "build")
    assert not [k for k in env if k.startswith("UV_") and k != "UV_PROJECT_ENVIRONMENT"]
    assert "HA_TOKEN" not in env
    assert env["HTTPS_PROXY"] == "http://proxy.invalid:3128"
    assert env["HOME"] == str(envs.root / ".uv-home")
    argv = envs.uv_argv("uv", tmp_path / "project")
    for option in (
        "--frozen",
        "--no-build",
        "--no-install-project",
        "--no-config",
        "--no-python-downloads",
    ):
        assert option in argv
    # uv must not compile: it would start the interpreter of the build.
    assert "--compile-bytecode" not in argv
    assert argv[argv.index("--link-mode") + 1] == "hardlink"
    assert argv[argv.index("--cache-dir") + 1] == str(envs.cache)
    assert argv[argv.index("--python") + 1] == str(PYTHON)


@needs_uv
async def test_an_environment_with_pip_or_uv_is_refused(
    tmp_path: Path, packages: Path
) -> None:
    wheel(packages, "pip", "99.0")
    wheel(
        packages,
        "tool",
        files={"tool/__init__.py": "", "tool-1.0.data/scripts/uv": "#!/bin/sh\n"},
    )
    envs = builder(tmp_path)
    for name, found in (("pip", "pip"), ("tool", "bin/uv")):
        result = await envs.build(AGENT_A, lock(tmp_path, packages, name))
        assert result.stage == "verify", result.error
        assert found in (result.error or "")
        assert envs.current(AGENT_A) is None


async def test_a_missing_interpreter_fails_before_uv(tmp_path: Path) -> None:
    envs = EnvBuilder(
        tmp_path / "envs", tmp_path / "cache", python=tmp_path / "none", uv="/no/uv"
    )
    result = await envs.build(AGENT_A, template())
    assert result.stage == "interpreter"
    assert envs.current(AGENT_A) is None


async def test_a_cancelled_build_kills_uv_and_removes_its_folder(
    tmp_path: Path,
) -> None:
    pid_file = tmp_path / "uv.pid"
    fake = tmp_path / "fake-uv"
    fake.write_text(f"#!/bin/sh\necho $$ > {pid_file}\nexec sleep 60\n")
    fake.chmod(0o755)
    envs = EnvBuilder(
        tmp_path / "envs", tmp_path / "cache", python=PYTHON, uv=str(fake)
    )
    task = asyncio.create_task(envs.build(AGENT_A, template()))
    for _ in range(200):
        if pid_file.exists() and pid_file.read_text().strip():
            break
        await asyncio.sleep(0.02)
    pid = int(pid_file.read_text())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.1)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert list(envs.folder(AGENT_A).iterdir()) == []


async def test_a_build_over_its_time_limit_fails(tmp_path: Path) -> None:
    fake = tmp_path / "fake-uv"
    fake.write_text("#!/bin/sh\nexec sleep 60\n")
    fake.chmod(0o755)
    envs = EnvBuilder(
        tmp_path / "envs",
        tmp_path / "cache",
        python=PYTHON,
        uv=str(fake),
        timeout=0.3,
    )
    result = await envs.build(AGENT_A, template())
    assert result.stage == "sync"
    assert "did not finish" in (result.error or "")


def test_cleanup_removes_half_built_folders(tmp_path: Path) -> None:
    envs = builder(tmp_path)
    folder = envs.folder(AGENT_A)
    for name in ("b-1-a", "b-2-b", "b-3-c", ".project-x"):
        (folder / name).mkdir(parents=True)
    (folder / "b-2-b" / "pyvenv.cfg").write_text("version_info = 3.14.0\n")
    (folder / CURRENT).symlink_to("b-2-b")
    (folder / PREVIOUS).symlink_to("b-1-a")
    (envs.root / ".uv-home").mkdir()
    assert envs.cleanup() == 2
    assert sorted(p.name for p in folder.iterdir()) == sorted(
        [CURRENT, PREVIOUS, "b-1-a", "b-2-b"]
    )
    assert (envs.root / ".uv-home").is_dir()
    assert envs.current(AGENT_A) == folder / "b-2-b"


def test_current_ignores_a_missing_or_incomplete_build(tmp_path: Path) -> None:
    """TASK-178: after a restore, ``current`` can name a missing build, or a
    build folder can be incomplete. Neither counts as the current build."""
    envs = builder(tmp_path)
    folder = envs.folder(AGENT_A)
    folder.mkdir(parents=True)
    (folder / CURRENT).symlink_to("b-gone")
    assert envs.current(AGENT_A) is None
    (folder / "b-gone").mkdir()
    assert envs.current(AGENT_A) is None
    (folder / "b-gone" / "pyvenv.cfg").write_text("version_info = 3.14.0\n")
    assert envs.current(AGENT_A) == folder / "b-gone"


@needs_uv
async def test_a_restore_without_environments_and_cache_builds_again(
    tmp_path: Path, packages: Path
) -> None:
    """TASK-178: the backup leaves out ``envs/`` and ``uv-cache/``. A build
    after a restore makes both folders again. A stale ``current`` link to
    a missing build becomes no ``previous`` link."""
    envs = builder(tmp_path)
    files = lock(tmp_path, packages, "demo")
    first = await envs.build(AGENT_A, files)
    assert first.ok, first.error
    data = tmp_path / "data"
    shutil.rmtree(data / "envs")
    shutil.rmtree(data / "uv-cache")
    assert envs.current(AGENT_A) is None
    again = await envs.build(AGENT_A, files)
    assert again.ok, again.error
    assert envs.current(AGENT_A) == envs.folder(AGENT_A) / str(again.build)
    assert (data / "uv-cache").is_dir()
    # Only the build folder is lost; the link stays.
    shutil.rmtree(envs.folder(AGENT_A) / str(again.build))
    third = await envs.build(AGENT_A, files)
    assert third.ok, third.error
    folder = envs.folder(AGENT_A)
    assert not (folder / PREVIOUS).is_symlink()
    assert envs.cleanup() == 0
    assert envs.current(AGENT_A) == folder / str(third.build)


def test_current_ignores_a_link_out_of_the_folder(tmp_path: Path) -> None:
    envs = builder(tmp_path)
    folder = envs.folder(AGENT_A)
    folder.mkdir(parents=True)
    (folder / CURRENT).symlink_to(tmp_path)
    assert envs.current(AGENT_A) is None


def test_top_level_modules_reads_top_level_and_record(tmp_path: Path) -> None:
    site = tmp_path / "site"
    one = site / "Some_Pkg-1.0.dist-info"
    one.mkdir(parents=True)
    (one / "top_level.txt").write_text("some_pkg\n_some_helper\n")
    two = site / "two-2.0.dist-info"
    two.mkdir()
    (two / "RECORD").write_text(
        "two/__init__.py,,\ntwo/__pycache__/x.pyc,,\nsingle.py,,\n"
        "fast.cpython-314-x86_64-linux-gnu.so,,\ntwo.libs/a.so,,\n"
        "two-2.0.dist-info/RECORD,,\n../../../bin/two,,\n"
    )
    assert top_level_modules(site, ("some-pkg", "two")) == (
        "some_pkg",
        "_some_helper",
        "two",
        "single",
        "fast",
    )
    with pytest.raises(Exception, match="no package three"):
        top_level_modules(site, ("three",))


# ------------------------------------------------------------ the sandbox


class _FakeUids:
    """A UID map for the sandbox service as root (review-66.4 S3)."""

    def __init__(self) -> None:
        self.uids: dict[str, int] = {}

    async def uid_for(self, agent_id: str) -> int:
        return self.uids.setdefault(agent_id, 30_001 + len(self.uids))


@pytest.fixture
async def sandbox(tmp_path: Path) -> Sandbox:
    base = tmp_path / "sbx"
    runtime = host_runtime(base)
    # The mount points of the image (design-code-first 8.1 and 9.2), and the
    # host CPython 3.14 as the interpreter of the sandbox root.
    for name in ("env", "opt/python/3.14"):
        (runtime.rootfs / name).mkdir(parents=True, exist_ok=True)
    runtime = Runtime(
        rootfs=runtime.rootfs,
        host_binds=(
            *runtime.host_binds,
            (str(PYTHON.parent.parent), "/opt/python/3.14"),
        ),
        chain_path=runtime.chain_path,
        seccomp=runtime.seccomp,
        new_keyring=runtime.new_keyring,
    )
    open_to_others(base)
    # As root (the app image), each workspace runs as its own outer UID.
    uids = _FakeUids() if os.geteuid() == 0 else None
    service = Sandbox(uids, base / "data", runtime, allow_same_uid=True)
    status = await service.probe()
    if not status.available:
        pytest.skip(f"bwrap cannot run on this host: {status.reason}")
    return service


SANDBOX_PY = "/opt/python/3.14/bin/python3.14"


@needs_uv
async def test_the_import_check_runs_in_the_sandbox(
    tmp_path: Path, packages: Path, sandbox: Sandbox
) -> None:
    check = SandboxImportCheck(lambda: sandbox, interpreter=SANDBOX_PY)
    envs = builder(tmp_path, check=check)
    good = await envs.build(AGENT_A, lock(tmp_path, packages, "demo"))
    assert good.ok, good.error
    bad = await envs.build(AGENT_A, lock(tmp_path, packages, "demo", "broken"))
    assert bad.stage == "check"
    assert "broken: RuntimeError: bad" in (bad.error or "")
    current = envs.current(AGENT_A)
    assert current is not None
    assert current.name == good.build


@needs_uv
async def test_the_sandbox_sees_the_environment_read_only_at_env(
    tmp_path: Path, packages: Path, sandbox: Sandbox
) -> None:
    envs = builder(tmp_path)
    assert (await envs.build(AGENT_A, lock(tmp_path, packages, "demo"))).ok
    build = envs.current(AGENT_A)
    assert build is not None
    code = """\
import json, os, shutil, site, sys
site.addsitedir("/env/lib/python3.14/site-packages")
import demo
out = {"x": demo.X, "file": demo.__file__, "version": list(sys.version_info[:2])}
out["path"] = os.environ["PATH"]
out["pip"] = shutil.which("pip") or shutil.which("pip3")
out["uv"] = shutil.which("uv")
for target in ("/env/new.txt", "/env/lib/python3.14/site-packages/demo/x.py"):
    try:
        open(target, "w").write("x")
        out[target] = "written"
    except OSError as err:
        out[target] = err.strerror
print(json.dumps(out))
"""
    data = await sandbox.run_scratch(
        AGENT_A,
        _limits(),
        "python",
        code,
        ro_binds=((build, ENV_MOUNT),),
        interpreter=SANDBOX_PY,
    )
    assert data["exit_code"] == 0, data["stderr"]
    out = json.loads(data["stdout"])
    assert out["x"] == 1
    assert out["file"].startswith("/env/")
    assert out["version"] == [3, 14]
    assert out["path"] == SANDBOX_PATH
    assert "/env" not in out["path"]
    # The environment adds no program: uv is only there when the root (here
    # the host /usr, which in the app image has uv) has it.
    assert out["uv"] == shutil.which("uv", path=SANDBOX_PATH)
    assert out["/env/new.txt"] == "Read-only file system"
    assert out["/env/lib/python3.14/site-packages/demo/x.py"] == "Read-only file system"
    assert not (build / "new.txt").exists()


def _limits() -> Any:
    from hagent_app.envs.check import CHECK_LIMITS  # noqa: PLC0415

    return CHECK_LIMITS


# The pinned argv of a Python run, as one string: one item for each word.
DEFAULT_ARGV = """
bwrap --unshare-user --unshare-pid --unshare-ipc --unshare-uts --unshare-net
--unshare-cgroup-try --die-with-parent --new-session --cap-drop ALL --uid
1000 --gid 1000 --hostname sandbox --ro-bind /srv/root / --dev /dev --size
67108864 --tmpfs /tmp --size 67108864 --tmpfs /dev/shm --remount-ro /dev
--dir /tmp/.hagent --perms 0444 --file 5 /tmp/.hagent/main.py --bind /srv/ws
/workspace --chdir /workspace --clearenv --setenv PATH
/usr/local/bin:/usr/bin:/bin --setenv HOME /tmp --setenv TMPDIR /tmp
--setenv LANG C.UTF-8 --setenv PYTHONNOUSERSITE 1 --setenv PYTHONSAFEPATH 1
--setenv PYTHONDONTWRITEBYTECODE 1 --setenv MPLBACKEND Agg --setenv
OMP_NUM_THREADS 1 --setenv OPENBLAS_NUM_THREADS 1 --setenv MKL_NUM_THREADS 1
--setenv VECLIB_MAXIMUM_THREADS 1 --setenv NUMEXPR_NUM_THREADS 1 --setenv
NUMEXPR_MAX_THREADS 1 --setenv RAYON_NUM_THREADS 2 --setenv
POLARS_MAX_THREADS 2 --setenv TOKIO_WORKER_THREADS 2 -- /usr/bin/python3 -I
/tmp/.hagent/main.py
""".split()  # noqa: SIM905 - one line for each list item is 79 lines


def test_the_default_sandbox_argv_has_no_env_bind(tmp_path: Path) -> None:
    """AC1: a pipeline run gets the same argv as before."""
    plain = bwrap_argv(
        Runtime(rootfs=Path("/srv/root")),
        Limits(),
        command_for("python"),
        workspace=Path("/srv/ws"),
        code_fd=5,
        code_name="main.py",
        seccomp_fd=None,
    )
    # The argv of the task base (impl2), item for item, with the thread
    # caps of TASK-187.
    assert plain == DEFAULT_ARGV
    runtime = Runtime(rootfs=tmp_path)
    with_env = bwrap_argv(
        runtime,
        Limits(),
        command_for("python", "/usr/local/bin/python3.14"),
        workspace=tmp_path,
        code_fd=5,
        code_name="main.py",
        seccomp_fd=None,
        ro_binds=((tmp_path / "b", ENV_MOUNT),),
    )
    index = with_env.index(ENV_MOUNT)
    assert with_env[index - 2 : index + 1] == ["--ro-bind", str(tmp_path / "b"), "/env"]
    assert "/usr/local/bin/python3.14" in with_env


# ------------------------------------------------------- the app and the flag


class FakeBuilder(EnvBuilder):
    """Records each build and makes an empty current build, or fails."""

    def __init__(self, root: Path) -> None:
        super().__init__(root / "envs", root / "uv-cache", python=PYTHON, uv="/no/uv")
        self.calls: list[tuple[str, EnvFiles]] = []
        self.fail = False
        self.cleanup_seconds = 0.0
        self.cleaning = False
        self.cleanups = 0
        self.during_cleanup: list[str] = []

    def cleanup(self) -> int:
        self.cleanups += 1
        self.cleaning = True
        try:
            time.sleep(self.cleanup_seconds)
            return super().cleanup()
        finally:
            self.cleaning = False

    async def build(self, agent_id: str, files: EnvFiles) -> BuildResult:
        self.calls.append((agent_id, files))
        if self.cleaning:
            self.during_cleanup.append(agent_id)
        if self.fail:
            return BuildResult(None, "sync", "no network")
        name = f"b-{files.digest[:16]}-test"
        folder = self.folder(agent_id)
        (folder / name).mkdir(parents=True, exist_ok=True)
        (folder / name / "pyvenv.cfg").write_text("version_info = 3.14.0\n")
        (folder / CURRENT).unlink(missing_ok=True)
        (folder / CURRENT).symlink_to(name)
        return BuildResult(name)


@dataclass
class Stack:
    session: aiohttp.ClientSession
    base: str
    ctx: AppContext
    repos: ReposComponent
    envs: EnvsComponent
    builder: FakeBuilder

    async def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        async with self.session.request(method, self.base + path, json=body) as resp:
            return resp.status, await resp.json()

    async def flag(self, on: bool) -> None:
        status, data = await self.call("PATCH", "/api/settings", {"code_agents": on})
        assert status == 200, data
        await self.idle()

    async def idle(self) -> None:
        await self.repos.idle()
        await self.envs.idle()

    async def create(self, **changes: Any) -> dict[str, Any]:
        status, data = await self.call(
            "POST", "/api/agents", {"definition": definition(**changes)}
        )
        assert status == 201, data
        await self.idle()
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
        await self.idle()
        return data  # type: ignore[no-any-return]

    @property
    def data(self) -> Path:
        return self.ctx.config.data_dir


async def _stack(
    fake_ha: FakeHA, data: Path, fake: FakeBuilder
) -> AsyncIterator[Stack]:
    config = Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=data)
    http = HttpServer(host="127.0.0.1", port=0)
    settings = SettingsComponent(http.events)
    http.add_routes(settings.routes())
    agents = AgentsComponent(http.events, code_agents=settings.code_agents)
    http.add_routes(agents.routes())
    repos = ReposComponent(http.events)
    envs = EnvsComponent(
        http.events, code_agents=settings.code_agents, builder=lambda _ctx: fake
    )
    app = App(config, [settings, agents, repos, envs, http])
    ctx = await app.start()
    try:
        async with aiohttp.ClientSession() as session:
            yield Stack(
                session, f"http://127.0.0.1:{http.port}", ctx, repos, envs, fake
            )
    finally:
        await app.stop()


@pytest.fixture
async def stack(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Stack]:
    async for item in _stack(fake_ha, tmp_path, FakeBuilder(tmp_path)):
        yield item


needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


async def test_flag_off_builds_nothing(stack: Stack) -> None:
    """AC1: with code_agents off, no uv runs and no folder appears."""
    agent = await stack.create()
    await stack.put(agent, instructions="Other text.")
    await stack.call("PATCH", "/api/settings", {"workspace_quota_mb": 64})
    await stack.idle()
    assert stack.builder.calls == []
    assert not (stack.data / "envs").exists()
    assert not (stack.data / "uv-cache").exists()


@needs_git
async def test_flag_off_stops_builds_for_existing_code_agents(stack: Stack) -> None:
    await stack.flag(True)
    agent = await stack.create(kind="code")
    assert len(stack.builder.calls) == 1
    await stack.flag(False)
    await stack.put(agent, instructions="Other text.")
    service = stack.envs.service
    assert service is not None
    assert await service.build(agent["id"], retry=True) == "off"
    assert len(stack.builder.calls) == 1


@needs_git
async def test_a_code_agent_gets_the_template_and_one_build(stack: Stack) -> None:
    await stack.flag(True)
    pipeline = await stack.create()
    agent = await stack.create(kind="code", name="Coder")
    assert [c[0] for c in stack.builder.calls] == [agent["id"]]
    assert stack.builder.calls[0][1] == template()
    # A definition change does not change the environment: no new build.
    await stack.put(agent, instructions="Other text.")
    assert len(stack.builder.calls) == 1
    record = await EnvStore(stack.ctx.db).get(agent["id"])
    assert record is not None
    assert record.built_digest == template().digest
    assert await EnvStore(stack.ctx.db).get(pipeline["id"]) is None
    service = stack.envs.service
    assert service is not None
    assert await service.build(pipeline["id"]) == "not_code"


@needs_git
async def test_turning_the_flag_on_builds_existing_code_agents(stack: Stack) -> None:
    await stack.flag(True)
    stack.builder.fail = True
    agent = await stack.create(kind="code")
    assert len(stack.builder.calls) == 1
    await stack.flag(False)
    stack.builder.fail = False
    await stack.flag(True)
    # A failed digest waits for a retry (app start), not for a flag change.
    assert len(stack.builder.calls) == 1
    service = stack.envs.service
    assert service is not None
    assert await service.build(agent["id"], retry=True) == "built"


@needs_git
async def test_a_failed_build_is_recorded_and_tried_again_at_start(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    fake = FakeBuilder(tmp_path)
    fake.fail = True
    async for stack in _stack(fake_ha, tmp_path, fake):
        await stack.flag(True)
        agent = await stack.create(kind="code")
        await stack.put(agent, instructions="Other text.")
        assert len(fake.calls) == 1
        record = await EnvStore(stack.ctx.db).get(agent["id"])
        assert record is not None
        assert record.failed_digest == template().digest
        assert record.error == "no network"
        assert record.built_digest is None
        assert stack.repos.service is not None
        rows = await stack.repos.service.events(agent["id"])
        assert [r["kind"] for r in rows] == ["env_build_failed"]
        assert rows[0]["detail"]["stage"] == "sync"
    fake.fail = False
    async for stack in _stack(fake_ha, tmp_path, fake):
        await stack.idle()
        assert len(fake.calls) == 2
        record = await EnvStore(stack.ctx.db).get(agent["id"])
        assert record is not None
        assert record.built_digest == template().digest
        assert record.failed_digest is None


@needs_git
async def test_the_template_is_copied_once(stack: Stack) -> None:
    """An app update with a new template changes no environment."""
    await stack.flag(True)
    agent = await stack.create(kind="code")
    first = template()
    newer = EnvFiles(first.pyproject + b"# newer\n", first.lock)
    store = EnvStore(stack.ctx.db, source=lambda: newer)
    assert await store.ensure(agent["id"]) == first
    service = stack.envs.service
    assert service is not None
    service.store = store
    assert await service.build(agent["id"]) == "current"
    assert len(stack.builder.calls) == 1
    # The tree keeps the first template.
    assert stack.repos.service is not None
    git = stack.repos.service.git(agent["id"])
    assert await git.blob(PYPROJECT) == first.pyproject


@needs_git
async def test_the_build_uses_the_stored_files_not_the_tree(stack: Stack) -> None:
    await stack.flag(True)
    agent = await stack.create(kind="code")
    assert stack.repos.service is not None
    tree = stack.repos.service.paths(agent["id"]).tree
    # The agent writes its own environment files into the tree.
    (tree / PYPROJECT).write_bytes(b'[project]\ndependencies = ["evil"]\n')
    (tree / LOCK).write_bytes(b"evil\n")
    # A new approved environment (an operator change) gets a build.
    store = EnvStore(stack.ctx.db)
    approved = EnvFiles(template().pyproject + b"# operator change\n", template().lock)

    def update(conn: Any) -> None:
        conn.execute(
            "UPDATE code_envs SET pyproject = ?, digest = ? WHERE agent_id = ?",
            (approved.pyproject, approved.digest, agent["id"]),
        )

    await stack.ctx.db.run(update)
    service = stack.envs.service
    assert service is not None
    assert await service.build(agent["id"]) == "built"
    assert stack.builder.calls[-1] == (agent["id"], approved)
    assert await store.ensure(agent["id"]) == approved


@needs_git
async def test_a_repository_with_the_old_placeholder_gets_the_template(
    stack: Stack,
) -> None:
    """A code agent of TASK-66.2 has a placeholder environment in its tree.
    The next sync commits the template as the operator."""
    await stack.flag(True)
    agent = await stack.create(kind="code")
    repos = stack.repos.service
    assert repos is not None
    git = repos.git(agent["id"])
    tree = repos.paths(agent["id"]).tree
    placeholder = {PYPROJECT: b"[project]\nname = 'agent'\n", LOCK: b"version = 1\n"}
    await git.commit_files(OPERATOR, "The placeholder of TASK-66.2", placeholder)
    for path, data in placeholder.items():
        (tree / path).write_bytes(data)
    report = await repos.sync(agent["id"])
    assert report is not None
    assert report.restored == ()
    assert report.commit is not None
    assert await git.blob(PYPROJECT) == template().pyproject
    assert await git.blob(LOCK) == template().lock
    assert (tree / LOCK).read_bytes() == template().lock


@needs_git
async def test_an_agent_cannot_change_its_environment(stack: Stack) -> None:
    """The tree files are a rendering. A change of the agent is written back,
    and no build follows."""
    await stack.flag(True)
    agent = await stack.create(kind="code")
    repos = stack.repos.service
    assert repos is not None
    tree = repos.paths(agent["id"]).tree
    (tree / PYPROJECT).write_bytes(b'[project]\ndependencies = ["evil"]\n')
    report = await repos.sync(agent["id"])
    assert report is not None
    assert [r.path for r in report.restored] == [PYPROJECT]
    assert (tree / PYPROJECT).read_bytes() == template().pyproject
    await stack.put(agent, instructions="Other text.")
    assert len(stack.builder.calls) == 1
    assert stack.builder.calls[0][1] == template()


@needs_git
async def test_no_build_runs_during_the_start_cleanup(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """S4: two settings events in a row. The second one must not start a
    build while the cleanup of the first one runs."""
    fake = FakeBuilder(tmp_path)
    async for stack in _stack(fake_ha, tmp_path, fake):
        await stack.flag(True)
        agent = await stack.create(kind="code")
        await stack.flag(False)
    # Without the link, the agent needs a new build.
    (fake.folder(agent["id"]) / CURRENT).unlink()
    fake.calls.clear()
    fake.cleanups = 0
    fake.cleanup_seconds = 0.5
    async for stack in _stack(fake_ha, tmp_path, fake):
        first = await stack.call("PATCH", "/api/settings", {"code_agents": True})
        second = await stack.call("PATCH", "/api/settings", {"workspace_quota_mb": 64})
        assert (first[0], second[0]) == (200, 200)
        await stack.idle()
        assert fake.cleanups == 1
        assert fake.calls
        assert fake.during_cleanup == []


@needs_git
async def test_a_start_after_a_restore_builds_each_environment_again(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """TASK-178: a restore brings back the database and the repositories,
    but no ``envs/`` and no ``uv-cache/``. The next start builds the
    environment of each code agent again from the approved files."""
    fake = FakeBuilder(tmp_path)
    async for stack in _stack(fake_ha, tmp_path, fake):
        await stack.flag(True)
        agent = await stack.create(kind="code")
        assert len(fake.calls) == 1
        assert fake.current(agent["id"]) is not None
    shutil.rmtree(tmp_path / "envs")
    if (tmp_path / "uv-cache").exists():
        shutil.rmtree(tmp_path / "uv-cache")
    async for stack in _stack(fake_ha, tmp_path, fake):
        await stack.idle()
        assert len(fake.calls) == 2
        assert fake.calls[1] == (agent["id"], template())
        assert fake.current(agent["id"]) is not None
        record = await EnvStore(stack.ctx.db).get(agent["id"])
        assert record is not None
        assert record.built_digest == template().digest


@needs_git
async def test_the_start_builds_the_recently_invoked_agents_first(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """TASK-178: after a restore no agent has an environment. The start
    builds the agents with recent invocations first."""
    fake = FakeBuilder(tmp_path)
    async for stack in _stack(fake_ha, tmp_path, fake):
        await stack.flag(True)
        # The agent list is in name order: "A quiet" comes first.
        quiet = await stack.create(kind="code", name="A quiet")
        busy = await stack.create(kind="code", name="B busy")
        assert [c[0] for c in fake.calls] == [quiet["id"], busy["id"]]

        def invoked(conn: Any, busy: dict[str, Any] = busy) -> None:
            conn.execute(
                "INSERT INTO code_invocations (invocation_id, agent_id, kind,"
                " mode, started_at, ended_at, wall_ms, status)"
                " VALUES ('inv-1', ?, 'event', 'live', 't', 't', 1.0, 'ok')",
                (busy["id"],),
            )

        await stack.ctx.db.run(invoked)
    shutil.rmtree(tmp_path / "envs")
    async for stack in _stack(fake_ha, tmp_path, fake):
        await stack.idle()
        assert [c[0] for c in fake.calls[2:]] == [busy["id"], quiet["id"]]


@needs_git
async def test_a_failed_start_build_after_a_restore_tries_again_on_demand(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """TASK-178: after a restore the start build fails (no network). An agent
    with no build in force does not wait for the next app start: a build on
    demand tries the failed digest again after ``RETRY_MISSING_SECONDS``.
    An agent with a build in force keeps ``failed_before``."""
    fake = FakeBuilder(tmp_path)
    async for stack in _stack(fake_ha, tmp_path, fake):
        await stack.flag(True)
        agent = await stack.create(kind="code")
        assert len(fake.calls) == 1
    shutil.rmtree(tmp_path / "envs")
    fake.fail = True
    async for stack in _stack(fake_ha, tmp_path, fake):
        await stack.idle()
        assert len(fake.calls) == 2
        service = stack.envs.service
        assert service is not None
        record = await EnvStore(stack.ctx.db).get(agent["id"])
        assert record is not None
        assert record.failed_digest == template().digest
        fake.fail = False
        start = time.monotonic()
        now = [start + RETRY_MISSING_SECONDS - 1]

        def clock(now: list[float] = now) -> float:
            return now[0]

        service.monotonic = clock
        assert await service.build(agent["id"]) == "failed_before"
        assert len(fake.calls) == 2
        now[0] = start + RETRY_MISSING_SECONDS + 1
        assert await service.build(agent["id"]) == "built"
        assert len(fake.calls) == 3
        assert fake.current(agent["id"]) is not None
        # A failed digest with an older build in force: no retry after the
        # delay. The old build keeps the agent running.
        await stack.ctx.db.run(
            lambda conn: conn.execute(
                "UPDATE code_envs SET built_digest = 'older' WHERE agent_id = ?",
                (agent["id"],),
            )
        )
        await service.store.failed(agent["id"], template().digest, "sync", "x")
        now[0] += 10 * RETRY_MISSING_SECONDS
        assert await service.build(agent["id"]) == "failed_before"
        assert len(fake.calls) == 3


async def test_the_check_uid_differs_from_the_worker_uid(tmp_path: Path) -> None:
    db = await Database.open(tmp_path / "uids.db")
    try:
        uids = SandboxUids(db)
        worker = await uids.uid_for(AGENT_A)
        check = await uids.uid_for(check_uid_key(AGENT_A))
        assert worker != check
        assert await uids.uid_for(check_uid_key(AGENT_A)) == check
    finally:
        await db.close()
