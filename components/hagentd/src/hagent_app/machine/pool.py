"""The live quota state of the machine pool (TASK-210.32, TASK-210.38,
design-machine decision D3).

The disk limit of a machine is the limit of a btrfs **qgroup** (quota group).
The kernel shows the qgroups of each btrfs file system in
``/sys/fs/btrfs/<UUID>/``. Each user can read these files, so the app reads
the state with no btrfs tool and no host script. Two states matter:

- ``consistent``: no disk limit of the pool holds while the qgroups are
  inconsistent;
- ``override``: with ``quota_override``, Incus passes the disk limits and can
  start a machine with a full disk. Root in a machine cannot pass them.

Only the host can change them: ``deploy/machine/hagent-qgroup-check.sh``.
"""

from __future__ import annotations

import fcntl
import json
import os
import struct
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

SYSFS = Path("/sys/fs/btrfs")
# The ioctls of btrfs that need no permission. ``FS_INFO`` gives the UUID of
# the file system at offset 16. ``INO_LOOKUP`` gives the ID of the subvolume of
# an open directory.
_FS_INFO = 0x8400941F
_FS_INFO_SIZE = 1024
_INO_LOOKUP = 0xD0009412
_INO_LOOKUP_SIZE = 4096
_FIRST_INODE = 256
# A volume with less free space than this is full. btrfs refuses a write of a
# file before the last bytes: it reserves 16 KiB and more for its tree.
FULL_BYTES = 4 * 1024 * 1024

SERVICE = "hagent-qgroup-check.service"
_START = f"Next step: start {SERVICE} on the host"
# The file that the host service writes, below ``root_dir``.
QGROUP_STATUS = "qgroup-status.json"
# The service writes the file each hour. A much older file means that it
# stopped.
QGROUP_STALE_SECONDS = 3 * 3600.0
# The state in this file for a host that holds the disk limits with no btrfs quota, for
# example with the size of a file system. The host checked the limits. Only root of the
# host can write the file, and ``hagent-qgroup-check.sh`` never writes this state.
OTHER_LIMIT = "other_limit"


@dataclass(frozen=True, slots=True)
class PoolState:
    """``quota``: the pool counts the disk use of each machine."""

    quota: bool
    consistent: bool
    override: bool


@dataclass(frozen=True, slots=True)
class DiskUse:
    """The disk use of one machine in bytes, with the shared image data."""

    used: int
    limit: int

    @property
    def full(self) -> bool:
        return self.limit - self.used < FULL_BYTES


@dataclass(frozen=True, slots=True)
class PoolProblem:
    """A fault of the pool for the System health page. ``message`` names the
    effect and the next step."""

    code: str
    message: str

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def _ioctl(path: Path, request: int, data: bytearray) -> bytearray:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        fcntl.ioctl(fd, request, data)
    finally:
        os.close(fd)
    return data


def filesystem_id(path: Path) -> str:
    """The UUID of the btrfs file system at ``path``. Raise ``OSError`` when
    it is no btrfs."""
    data = _ioctl(path, _FS_INFO, bytearray(_FS_INFO_SIZE))
    return str(uuid.UUID(bytes=bytes(data[16:32])))


def subvolume_id(path: Path) -> int:
    """The ID of the btrfs subvolume of the directory ``path``."""
    data = bytearray(_INO_LOOKUP_SIZE)
    struct.pack_into("=QQ", data, 0, 0, _FIRST_INODE)
    found: int = struct.unpack_from("=Q", _ioctl(path, _INO_LOOKUP, data))[0]
    return found


def _number(path: Path) -> int:
    return int(path.read_text())


class Pool:
    """Reads the quota state of the pool at ``pool_dir``. Each method blocks
    for a few file reads, and gives ``None`` when the kernel shows no state,
    for example when the pool is not mounted."""

    def __init__(self, pool_dir: str, sysfs: Path = SYSFS) -> None:
        self._pool_dir = Path(pool_dir)
        self._sysfs = sysfs

    def _folder(self) -> Path:
        return self._sysfs / filesystem_id(self._pool_dir)

    def state(self) -> PoolState | None:
        try:
            folder = self._folder()
            override = _number(folder / "quota_override") == 1
        except OSError, ValueError:
            return None
        try:
            enabled = _number(folder / "qgroups" / "enabled") == 1
            consistent = _number(folder / "qgroups" / "inconsistent") == 0
        except OSError, ValueError:
            # The folder exists only while the quotas are on.
            return PoolState(quota=False, consistent=False, override=override)
        return PoolState(enabled, consistent, override)

    def use(self, volume: str) -> DiskUse | None:
        """The disk use of the machine volume ``volume`` (a host path).
        ``None`` also when the volume has no limit."""
        try:
            group = self._folder() / "qgroups" / f"0_{subvolume_id(Path(volume))}"
            used = _number(group / "referenced")
            limit = _number(group / "max_referenced")
        except OSError, ValueError:
            return None
        return DiskUse(used, limit) if limit else None


def pool_problems(
    state: PoolState | None, status: str | None, *, other_limit: bool = False
) -> list[PoolProblem]:
    """The faults of the pool. ``status`` is the fault in the status file of
    the host service (``status_problem``). With ``other_limit``, the host holds the
    limits with no btrfs quota. A quota state that the app can read still counts."""
    if state is None and other_limit:
        found = []
    elif state is None:
        text = (
            "The app cannot read the quota state of the machine pool, so it does"
            " not know if the disk limits hold. Next step: make sure that Incus"
            " runs and has mounted the pool, then restart the app"
        )
        found = [PoolProblem("pool_unknown", text)]
    elif not state.quota:
        text = (
            "The quotas of the machine pool are off, so no machine has a disk"
            " limit. Next step: run 'btrfs quota enable' on the pool"
        )
        found = [PoolProblem("quota_off", text)]
    else:
        found = []
        if not state.consistent:
            text = (
                "The quota data of the machine pool is inconsistent, so no disk"
                " limit of a machine holds. The host service repairs this in some"
                f" seconds. If this message stays: {_START.lower()}"
            )
            found.append(PoolProblem("quota_inconsistent", text))
        if not state.override:
            text = (
                "The switch quota_override of the machine pool is off, so a"
                f" machine with a full disk cannot always start. {_START}"
            )
            found.append(PoolProblem("override_off", text))
    if status is not None:
        found.append(PoolProblem("service", f"{status}. {_START}"))
    return found


# The fault of each state that the host service writes.
_STATES = {
    "consistent": None,
    OTHER_LIMIT: None,
    # The service repaired the pool.
    "rescanned": None,
    "rescan_failed": "The quota service could not repair the quota data",
    "quota_off": "The quota service found no quotas on the machine pool",
    "check_failed": "The check of the quota service failed. Its journal has the"
    " cause, for example a wrong POOL_PATH",
}


def has_other_limit(path: Path, now: float) -> bool:
    """True when a fresh status file has the state ``OTHER_LIMIT``."""
    try:
        state = json.loads(path.read_text())["state"]
    except OSError, ValueError, TypeError, KeyError:
        return False
    return bool(state == OTHER_LIMIT) and status_problem(path, now) is None


def status_problem(path: Path, now: float) -> str | None:
    """The fault in the status file of the host service, or ``None``."""
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return "The quota service of the host wrote no result"
    except (OSError, ValueError) as err:
        return f"The app cannot read the result of the quota service: {err}"
    if not isinstance(data, dict):
        return "The result of the quota service is not an object"
    checked = data.get("checked_at")
    if not isinstance(checked, (int, float)) or now - checked > QGROUP_STALE_SECONDS:
        return "The last result of the quota service is too old: it does not run"
    state = str(data.get("state"))
    return _STATES.get(state, f"The quota service gave the unknown state {state!r}")
