"""``deploy/standalone/build.sh`` puts the commit and the build time into the
image (TASK-285). The test runs the script with a stub for Podman."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from hagent_app.build_info import COMMIT_ENV, TIME_ENV, read_build_info

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = Path("deploy") / "standalone" / "build.sh"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """A source folder with the build script and no git data."""
    root = tmp_path / "source"
    _write(root / "VERSION", "0.6.0\n")
    _write(root / SCRIPT, (ROOT / SCRIPT).read_text(encoding="utf-8"))
    _write(root / "scripts" / "package-app.sh", '#!/bin/sh\necho "$1"\n')
    _write(tmp_path / "bin" / "podman", '#!/bin/sh\nprintf "%s\\n" "$@" > "$ARGS"\n')
    return root


def _env(tmp_path: Path, **more: str) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("GIT_", "HAGENT_BUILD_"))
    }
    env |= {
        "PATH": f"{tmp_path / 'bin'}:{env['PATH']}",
        "ARGS": str(tmp_path / "args"),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    return env | more


def _build(tmp_path: Path, root: Path, **env: str) -> dict[str, str]:
    """Run the script. Return the two build arguments of the build data."""
    subprocess.run(  # noqa: S603 - a script of the repository
        ["/bin/bash", str(root / SCRIPT)],
        env=_env(tmp_path, **env),
        check=True,
        capture_output=True,
    )
    args = (tmp_path / "args").read_text(encoding="utf-8").splitlines()
    found = dict(a.split("=", 1) for a in args if a.startswith("HAGENT_BUILD_"))
    assert found.keys() == {COMMIT_ENV, TIME_ENV}
    return found


def _git(tmp_path: Path, root: Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    git = shutil.which("git")
    assert git is not None
    return subprocess.run(  # noqa: S603 - fixed commands
        [git, "-C", str(root), *who, *args],
        env=_env(tmp_path),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _commit(tmp_path: Path, root: Path) -> str:
    _git(tmp_path, root, "init", "--quiet")
    _git(tmp_path, root, "add", "-A")
    _git(tmp_path, root, "commit", "--quiet", "-m", "one")
    return _git(tmp_path, root, "rev-parse", "--short=8", "HEAD")


def test_the_commit_comes_from_git(tmp_path: Path, source: Path) -> None:
    head = _commit(tmp_path, source)
    found = _build(tmp_path, source)
    assert found[COMMIT_ENV] == head
    # The app reads the form that the script writes.
    read = read_build_info(found, source / "VERSION")
    assert read.commit == head
    assert read.built_at is not None


def test_a_change_of_the_sources_shows_as_dirty(tmp_path: Path, source: Path) -> None:
    head = _commit(tmp_path, source)
    _write(source / "new-file", "not in the commit\n")
    assert _build(tmp_path, source)[COMMIT_ENV] == f"{head}-dirty"


def test_a_folder_with_no_git_data_has_no_commit(tmp_path: Path, source: Path) -> None:
    # The repository of a parent folder is not the one of the sources.
    _write(tmp_path / "other", "x\n")
    _git(tmp_path, tmp_path, "init", "--quiet")
    _git(tmp_path, tmp_path, "add", "other")
    _git(tmp_path, tmp_path, "commit", "--quiet", "-m", "one")
    found = _build(tmp_path, source)
    assert found[COMMIT_ENV] == ""
    assert read_build_info(found, source / "VERSION").built_at is not None


def test_the_environment_replaces_both_values(tmp_path: Path, source: Path) -> None:
    _commit(tmp_path, source)
    given = {COMMIT_ENV: "abcdef12", TIME_ENV: "2026-12-29T14:20:00Z"}
    assert _build(tmp_path, source, **given) == given
