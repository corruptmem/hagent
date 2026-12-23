"""``deploy/machine/update-agent.sh`` updates the default agent of a machine
that exists (TASK-210.19), and the files that load the env file in either
layout (TASK-256).

There is no Incus here. A fake ``incus`` runs each command of ``incus exec``
on this computer, with a temporary folder as the root of the machine. So the
tests run the real scripts, also the part that runs in the machine.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[3] / "deploy/machine"
SCRIPT = DEPLOY / "update-agent.sh"
INSIDE = DEPLOY / "update-agent-inside.sh"
IMAGE_FILES = DEPLOY / "image/rootfs"
MACHINE = "hagent-a1b2c3"
LIB = "usr/local/lib/hagent-agent"
VERSION = "agent-20261210t120000z-abc123"
# The files of the image that load the env file (TASK-256).
ENV_FILES = (
    "etc/systemd/system/hagent-agent.service",
    "etc/systemd/system/hagent-runner.service",
    "etc/systemd/system/service.d/10-hagent-env.conf",
    "etc/profile.d/hagent.sh",
)
OLD_DROPIN = "etc/systemd/system/service.d/05-hagent-env-old-layout.conf"
OLD_PROFILE = "etc/profile.d/hagent-old-layout.sh"
OLD_SETTINGS = (
    "# The old text.\nHAGENT_AGENT_MODEL=openai/gpt-5.2\n"
    "HAGENT_AGENT_PORT=8700\nHAGENT_AGENT_MAX_TOKENS=4096\nEXTRA=a=b\n"
)

pytestmark = pytest.mark.skipif(
    not all(shutil.which(t) for t in ("bash", "xz", "tar", "awk", "cmp")),
    reason="the script needs bash, xz, tar, awk and cmp",
)

STUBS = {
    "incus": """
        echo "incus $*" >> "$FAKE/log"
        case $1 in
            query) cat "$FAKE/snapshots" ;;
            exec)
                [ -e "$FAKE/stopped" ] && exit 1
                while [ "$1" != -- ]; do shift; done
                shift
                exec "$@"
                ;;
        esac
    """,
    "systemctl": """
        echo "systemctl $*" >> "$FAKE/log"
        case $1 in
            start) [ ! -e "$FAKE/start-fails" ] && echo 42 > "$FAKE/pid" ;;
            stop) echo 0 > "$FAKE/pid" ;;
            show) cat "$FAKE/pid" ;;
            is-active) [ "$(cat "$FAKE/pid")" != 0 ] ;;
        esac
    """,
    "curl": 'cat "$FAKE/self"',
    "journalctl": "echo journal",
}


def _write(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)


def _rootfs(path: Path, *, python: str = "exit 0") -> None:
    """A small rootfs.tar.xz with the names of the real one."""
    files = {
        f"{LIB}/venv/bin/python": (f"#!/bin/sh\n{python}\n", 0o755),
        f"{LIB}/src/hagent_agent/worker.py": ("new", 0o644),
        "etc/hagent-agent/instructions.md": ("new instructions", 0o644),
        "etc/hagent-image": ("IMAGE_ALIAS=x\nIMAGE_VERSION=2\nSNAPSHOT=new\n", 0o644),
        "etc/passwd": ("must not change", 0o644),
    }
    for name in ("etc/default/hagent-agent", *ENV_FILES):
        files[name] = ((IMAGE_FILES / name).read_text(), 0o644)
    with tarfile.open(path, "w:xz") as tar:
        for name, (text, mode) in files.items():
            info = tarfile.TarInfo(f"./{name}")
            info.size = len(text.encode())
            info.mode = mode
            tar.addfile(info, io.BytesIO(text.encode()))


@dataclass
class Host:
    fake: Path
    root: Path
    rootfs: Path

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": f"{self.fake / 'bin'}:{os.environ['PATH']}",
            "FAKE": str(self.fake),
            "HAGENT_UPDATE_ROOT": str(self.root),
            "HAGENT_UPDATE_WAIT": "0",
        }
        command = [str(SCRIPT), *args, MACHINE, str(self.rootfs)]
        return subprocess.run(  # noqa: S603 - the script of this repository
            command, env=env, capture_output=True, text=True, check=False, timeout=60
        )

    def read(self, name: str) -> str:
        return (self.root / name).read_text()

    def log(self) -> list[str]:
        """The changes of the service."""
        lines = (self.fake / "log").read_text().splitlines()
        words = [x.split()[1] for x in lines if x.startswith("systemctl")]
        return [w for w in words if w not in {"show", "is-active"}]

    def log_is_empty(self) -> bool:
        return self.log() == []

    def files(self) -> dict[str, str]:
        found = (p for p in self.root.rglob("*") if p.is_file() or p.is_symlink())
        return {str(p.relative_to(self.root)): os.path.realpath(p) for p in found}


@pytest.fixture
def host(tmp_path: Path) -> Host:
    """A machine of image version 1 with a saved version, in the layout
    before TASK-256: the env file is /opt/hagent/env, and /usr/bin/hagent
    and /root/AGENTS.md are the links of that image."""
    fake = tmp_path / "fake"
    root = tmp_path / "root"
    for name, body in STUBS.items():
        _write(fake / "bin" / name, f"#!/bin/sh\n{body}\n", 0o755)
    _write(fake / "snapshots", f'["/1.0/instances/{MACHINE}/snapshots/{VERSION}"]')
    _write(fake / "self", '{"routes": [{"path": "/inbox"}]}')
    _write(fake / "pid", "41\n")
    _write(root / LIB / "src/hagent_agent/server.py", "old")
    _write(root / "etc/hagent-agent/instructions.md", "old, with my changes")
    _write(root / "etc/default/hagent-agent", OLD_SETTINGS)
    _write(root / "etc/systemd/system/hagent-agent.service", "old unit")
    _write(root / "etc/hagent-image", "IMAGE_ALIAS=x\nIMAGE_VERSION=1\nSNAPSHOT=old\n")
    _write(root / "etc/passwd", "mine")
    _write(root / "opt/hagent/env", "HAGENT_SOCKET=/run/hagent/hagent.sock\n")
    (root / "root").mkdir()
    (root / "root/AGENTS.md").symlink_to("/hagent/AGENTS.md")
    (root / "usr/bin").mkdir(parents=True)
    (root / "usr/bin/hagent").symlink_to("/opt/hagent/hagent")
    rootfs = tmp_path / "rootfs.tar.xz"
    _rootfs(rootfs)
    return Host(fake, root, rootfs)


def _assert_updated(host: Host) -> None:
    assert host.read(f"{LIB}/src/hagent_agent/worker.py") == "new"
    assert not (host.root / LIB / "src/hagent_agent/server.py").exists()
    assert host.read("etc/hagent-agent/instructions.md") == "new instructions"
    before = "etc/hagent-agent/before-image-2"
    assert host.read(f"{before}/instructions.md") == "old, with my changes"
    assert host.read(f"{before}/hagent-agent") == OLD_SETTINGS
    assert host.read(f"{before}/hagent-agent.service") == "old unit"
    for name in ENV_FILES:
        assert host.read(name) == (IMAGE_FILES / name).read_text(), name
        assert "/hagent/run/env" in host.read(name), name
    lines = host.read("etc/default/hagent-agent").splitlines()
    values = [x for x in lines if x and not x.startswith("#")]
    assert values == [
        "HAGENT_AGENT_MODEL=openai/gpt-5.2",
        "HAGENT_AGENT_MAX_TOKENS=4096",
        "HAGENT_AGENT_HISTORY_TOKENS=60000",
        "HAGENT_AGENT_CACHE=1h",
        "EXTRA=a=b",
    ]
    link = host.root / "root/AGENTS.md"
    assert str(link.readlink()) == "/hagent/run/AGENTS.md"
    assert not (host.root / "usr/bin/hagent").is_symlink()
    # The Debian packages stay, so the snapshot of the image stays too.
    image = host.read("etc/hagent-image").splitlines()
    assert image == ["IMAGE_ALIAS=x", "IMAGE_VERSION=2", "SNAPSHOT=old"]
    assert host.read("etc/passwd") == "mine"
    assert sorted(p.name for p in (host.root / LIB).parent.iterdir()) == [
        "hagent-agent"
    ]


def _assert_old_layout_files(host: Host, *, present: bool) -> None:
    for name in (OLD_DROPIN, OLD_PROFILE):
        assert (host.root / name).exists() == present, name
    if present:
        assert "EnvironmentFile=-/opt/hagent/env" in host.read(OLD_DROPIN)
        assert ". /opt/hagent/env" in host.read(OLD_PROFILE)


def _move_to_new_layout(host: Host) -> None:
    """What the next start by the app does: /opt/hagent is an empty folder,
    and /hagent/run holds the env file."""
    (host.root / "opt/hagent/env").unlink()
    _write(host.root / "hagent/run/env", "HAGENT_SOCKET=/hagent/ipc/hagent.sock\n")


def test_the_update_replaces_the_agent_and_keeps_the_settings(host: Host) -> None:
    done = host.run()
    assert done.returncode == 0, done.stderr
    assert "image version 1, new version 2" in done.stdout
    assert VERSION in done.stdout
    assert host.log() == ["stop", "daemon-reload", "start"]
    _assert_updated(host)

    # A second run changes nothing.
    again = host.run()
    assert again.returncode == 0, again.stderr
    assert "has this version already" in again.stdout
    assert host.log() == ["stop", "daemon-reload", "start"]
    _assert_updated(host)


def test_a_machine_of_the_old_layout_keeps_its_env_until_the_move(
    host: Host,
) -> None:
    """The update can come before the app moves the machine: the new files
    load /opt/hagent/env until the move, and /hagent/run/env after it. A run
    of the update after the move removes the files of the old layout."""
    plan = host.run("--dry-run")
    assert "old layout" in plan.stdout
    done = host.run()
    assert done.returncode == 0, done.stderr
    _assert_updated(host)
    _assert_old_layout_files(host, present=True)
    # systemd reads the unit, then the drop-ins in the order of their names:
    # the old env file first, then the new one. Each one is optional.
    assert OLD_DROPIN.rsplit("/", 1)[1] < "10-hagent-env.conf"

    _move_to_new_layout(host)
    again = host.run()
    assert again.returncode == 0, again.stderr
    assert "Removed the files of the old layout." in again.stdout
    _assert_old_layout_files(host, present=False)
    assert not (host.root / "opt/hagent").exists()
    assert host.log() == ["stop", "daemon-reload", "start", "daemon-reload"]


def test_a_dry_run_after_the_move_changes_nothing(host: Host) -> None:
    """Review of TASK-256: at the same image version, a dry run keeps the
    files of the old layout. Only a real run removes them."""
    done = host.run()
    assert done.returncode == 0, done.stderr
    _move_to_new_layout(host)
    (host.fake / "log").write_text("")
    before = host.files()
    dry = host.run("--dry-run")
    assert dry.returncode == 0, dry.stderr
    assert host.files() == before
    _assert_old_layout_files(host, present=True)
    assert (host.root / "opt/hagent").is_dir()
    assert "daemon-reload" not in host.log()


def test_a_machine_of_the_new_layout_gets_no_old_layout_files(host: Host) -> None:
    """The app moved the machine before the update."""
    _move_to_new_layout(host)
    plan = host.run("--dry-run")
    assert "has the /hagent layout" in plan.stdout
    done = host.run()
    assert done.returncode == 0, done.stderr
    _assert_updated(host)
    _assert_old_layout_files(host, present=False)
    assert not (host.root / "opt/hagent").exists()


def test_a_dry_run_changes_nothing(host: Host) -> None:
    before = host.files()
    done = host.run("--dry-run")
    assert done.returncode == 0, done.stderr
    assert "HAGENT_AGENT_MODEL=openai/gpt-5.2" in done.stdout
    assert "HAGENT_AGENT_PORT" not in done.stdout
    assert "Dry run: no change." in done.stdout
    assert host.files() == before
    assert host.read("etc/hagent-agent/instructions.md") == "old, with my changes"
    assert host.log_is_empty()


def test_the_update_runs_again_after_a_failure(host: Host) -> None:
    (host.fake / "start-fails").touch()
    failed = host.run()
    assert failed.returncode == 1
    assert "run it again" in failed.stderr or "run the update again" in failed.stderr
    assert "IMAGE_VERSION=1" in host.read("etc/hagent-image")
    (host.fake / "start-fails").unlink()
    done = host.run()
    assert done.returncode == 0, done.stderr
    _assert_updated(host)


def test_the_files_of_the_operator_stay(host: Host) -> None:
    (host.root / "root/AGENTS.md").unlink()
    _write(host.root / "root/AGENTS.md", "mine")
    done = host.run()
    assert done.returncode == 0, done.stderr
    assert host.read("root/AGENTS.md") == "mine"


@pytest.mark.parametrize("case", ["none", "broken", "stopped", "old app", "bad agent"])
def test_the_update_refuses_before_a_change(host: Host, case: str) -> None:
    text = {
        "none": "no saved version",
        "broken": "no saved version",
        "stopped": "does not run",
        "old app": "update the app first",
        "bad agent": "the old one still runs",
    }[case]
    if case == "none":
        _write(host.fake / "snapshots", "[]")
    elif case == "broken":
        name = VERSION.replace("agent", "broken", 1)
        _write(host.fake / "snapshots", f'["/1.0/instances/{MACHINE}/{name}"]')
    elif case == "stopped":
        (host.fake / "stopped").touch()
    elif case == "old app":
        _write(host.fake / "self", '{"routes": [{"path": "/self"}]}')
    else:
        _rootfs(host.rootfs, python="exit 1")
    done = host.run()
    assert done.returncode == 1
    assert text in done.stderr
    assert host.log_is_empty()
    assert host.read(f"{LIB}/src/hagent_agent/server.py") == "old"
    assert host.read("etc/hagent-agent/instructions.md") == "old, with my changes"
    assert "IMAGE_VERSION=1" in host.read("etc/hagent-image")


def test_a_damaged_image_file_is_refused(host: Host) -> None:
    host.rootfs.write_bytes(host.rootfs.read_bytes()[:-40])
    done = host.run()
    assert done.returncode == 1
    assert "is not the rootfs.tar.xz of a machine image" in done.stderr
    assert host.log_is_empty()


def test_shellcheck_finds_nothing() -> None:
    shellcheck = shutil.which("shellcheck")
    if shellcheck is None:
        pytest.skip("shellcheck is not installed")
    command = [shellcheck, str(SCRIPT), str(INSIDE)]
    done = subprocess.run(  # noqa: S603 - a fixed command
        command, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stdout
