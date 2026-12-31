"""TASK-210.32 and TASK-210.38: the quota state of the machine pool, and the
host script that keeps it good. A fake sysfs and a fake ``btrfs`` stand in for
the host. ``test_machine_incus.py`` has the tests on a real pool."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest
from hagent_app.machine import pool as pool_module
from hagent_app.machine.pool import (
    Pool,
    PoolState,
    pool_problems,
    status_problem,
)
from helpers.wait import WAIT_SECONDS

UUID = "16ad0f9c-0000-4000-8000-000000000001"
GOOD = PoolState(quota=True, consistent=True, override=True)


def _sysfs(root: Path, *, inconsistent: int = 0, override: int = 1) -> Path:
    qgroups = root / UUID / "qgroups"
    qgroups.mkdir(parents=True)
    (root / UUID / "quota_override").write_text(f"{override}\n")
    (qgroups / "enabled").write_text("1\n")
    (qgroups / "inconsistent").write_text(f"{inconsistent}\n")
    return root


@pytest.fixture
def pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Pool:
    monkeypatch.setattr(pool_module, "filesystem_id", lambda _path: UUID)
    monkeypatch.setattr(pool_module, "subvolume_id", lambda _path: 258)
    return Pool(str(tmp_path), _sysfs(tmp_path / "sysfs"))


# ------------------------------------------------------------- the reader


def test_the_live_state_of_the_pool(pool: Pool, tmp_path: Path) -> None:
    folder = tmp_path / "sysfs" / UUID
    assert pool.state() == GOOD
    (folder / "qgroups" / "inconsistent").write_text("1\n")
    (folder / "quota_override").write_text("0\n")
    assert pool.state() == PoolState(quota=True, consistent=False, override=False)
    (folder / "qgroups" / "inconsistent").unlink()
    (folder / "qgroups" / "enabled").unlink()
    state = pool.state()
    assert state is not None
    assert not state.quota


# ----------------------------------------------------------- the problems


@pytest.mark.parametrize(
    ("state", "code", "word"),
    [
        (None, "pool_unknown", "does not know"),
        (PoolState(False, False, True), "quota_off", "btrfs quota enable"),
        (PoolState(True, False, True), "quota_inconsistent", "no disk limit"),
        (PoolState(True, True, False), "override_off", "cannot always start"),
    ],
)
def test_each_fault_names_the_effect_and_the_next_step(
    state: PoolState | None, code: str, word: str
) -> None:
    [problem] = pool_problems(state, None)
    assert problem.code == code
    assert word in problem.message
    assert "ext step" in problem.message or "start hagent-qgroup" in problem.message


# -------------------------------------------------------- the host script

SCRIPT = Path(__file__).parents[3] / "deploy" / "machine" / "hagent-qgroup-check.sh"
# A fake btrfs. It logs each call. The file ``bad`` holds the number of
# rescans until the state is good.
BTRFS = """#!/bin/sh
cd "$(dirname "$0")"
echo "$*" >>calls
bad=$(cat bad)
case "$1 $2" in
"qgroup show")
    if [ -e show_error ]; then cat show_error >&2; exit 1; fi
    if [ "$bad" -gt 0 ]; then echo "WARNING: qgroup data inconsistent" >&2; fi ;;
"quota rescan")
    if [ "$bad" -gt 0 ]; then echo $((bad - 1)) >bad; fi
    if [ "$bad" = 1 ]; then echo 0 >"$FLAG"; fi ;;
esac
"""


class Host:
    def __init__(self, root: Path, *, bad: int = 0, override: int = 0) -> None:
        self.bin = root / "bin"
        self.bin.mkdir()
        self.status = root / "status.json"
        self.folder = _sysfs(root / "sys", inconsistent=bad, override=override) / UUID
        for name, text in (("btrfs", BTRFS), ("findmnt", f"#!/bin/sh\necho {UUID}\n")):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.set_bad(bad)
        self.env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "POOL_PATH": str(root / "pool"),
            "STATUS": str(self.status),
            "SYSFS": str(root / "sys"),
            "FLAG": str(self.folder / "qgroups" / "inconsistent"),
            "POLL": "0.05",
        }

    def set_bad(self, rescans: int) -> None:
        (self.bin / "bad").write_text(f"{rescans}\n")
        (self.folder / "qgroups" / "inconsistent").write_text(f"{int(rescans > 0)}\n")

    def once(self) -> str:
        subprocess.run(  # noqa: S603
            ["/bin/sh", str(SCRIPT)], env=self.env, check=True, capture_output=True
        )
        return self.state()

    def state(self) -> str:
        return str(json.loads(self.status.read_text())["state"])

    def calls(self) -> list[str]:
        path = self.bin / "calls"
        return path.read_text().splitlines() if path.exists() else []

    def override(self) -> str:
        return (self.folder / "quota_override").read_text().strip()


def test_one_check_turns_the_switch_on(tmp_path: Path) -> None:
    host = Host(tmp_path)
    assert host.once() == "consistent"
    assert host.override() == "1"
    assert [c.split()[:2] for c in host.calls()] == [["qgroup", "show"]]
    assert status_problem(host.status, time.time()) is None


def test_a_rescan_that_never_works_is_a_fault(tmp_path: Path) -> None:
    host = Host(tmp_path, bad=99)
    assert host.once() == "rescan_failed"
    assert sum("quota rescan" in c for c in host.calls()) == 3
    assert "could not repair" in (status_problem(host.status, time.time()) or "")


@pytest.mark.parametrize(
    ("error", "state"),
    [
        ("ERROR: cannot find the qgroup: quotas not enabled", "quota_off"),
        ("ERROR: cannot access: No such file or directory", "check_failed"),
    ],
)
def test_a_failed_show_is_not_consistent(
    tmp_path: Path, error: str, state: str
) -> None:
    host = Host(tmp_path)
    (host.bin / "show_error").write_text(error)
    assert host.once() == state
    assert status_problem(host.status, time.time()) is not None


def _until(done: object, seconds: float = WAIT_SECONDS) -> None:
    assert callable(done)
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "the watch did not act"
        time.sleep(0.02)


def test_the_watch_acts_on_each_change(tmp_path: Path) -> None:
    host = Host(tmp_path)
    process = subprocess.Popen(  # noqa: S603
        ["/bin/sh", str(SCRIPT), "--watch"],
        env=host.env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _until(host.status.exists)
        assert host.state() == "consistent"
        # A quiet pool gets no btrfs command.
        time.sleep(0.3)
        assert len(host.calls()) == 1
        host.set_bad(1)
        _until(lambda: host.state() == "rescanned")
        # A new mount of the pool turns the switch off.
        (host.folder / "quota_override").write_text("0\n")
        _until(lambda: host.override() == "1")
        assert process.poll() is None
    finally:
        process.terminate()
        process.wait(timeout=10)
