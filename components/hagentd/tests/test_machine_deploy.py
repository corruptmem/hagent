"""The machine drop-in of the standalone install agrees with the machine
settings (TASK-210.12).

Incus reads each path that the app sends as a host path. So each default
host path of ``MachineConfig`` must be inside a mount of the drop-in that
has the same path in the container as on the host.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

import pytest
from hagent_app.common.host_memory import memory_limit
from hagent_app.machine.config import MachineConfig, default_held_mib
from hagent_app.machine.egress import EgressLimits

REPO = Path(__file__).resolve().parents[3]
DROP_IN = REPO / "deploy/machine/hagent.container.d-machine.conf"
IMAGE_FILES = REPO / "deploy/machine/image/rootfs"


def _volumes() -> dict[str, tuple[str, set[str]]]:
    """The ``Volume=`` lines of the drop-in: host path to (container path,
    options)."""
    volumes: dict[str, tuple[str, set[str]]] = {}
    for raw in DROP_IN.read_text().splitlines():
        line = raw.strip()
        if not line.startswith("Volume="):
            continue
        host, container, *rest = line.removeprefix("Volume=").split(":")
        options = set(rest[0].split(",")) if rest else set()
        volumes[host] = (container, options)
    return volumes


def _mount_of(path: str, volumes: dict[str, tuple[str, set[str]]]) -> str | None:
    """The host path of the deepest mount that holds ``path``."""
    matches = [
        host
        for host in volumes
        if PurePosixPath(path).is_relative_to(PurePosixPath(host))
    ]
    return max(matches, key=len, default=None)


def test_each_mount_has_the_same_path_in_the_container() -> None:
    volumes = _volumes()
    assert volumes
    for host, (container, _) in volumes.items():
        assert host == container


def test_the_held_memory_follows_the_memory_of_the_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-210.31 S2: 512 MiB is too much for a host with 2 GB."""
    gib = 1024**3
    sizes = {None: 128, gib: 128, 2 * gib: 170, 3 * gib: 341, 4 * gib: 512}
    for memory, held in {**sizes, 64 * gib: 512}.items():
        assert default_held_mib(memory) == held
    proc, cgroup = tmp_path / "proc", tmp_path / "cgroup"
    (proc / "self").mkdir(parents=True)
    cgroup.mkdir()
    assert memory_limit(proc, cgroup) is None
    (proc / "meminfo").write_text("MemTotal:  4194304 kB\nMemFree: 1 kB\n")
    assert memory_limit(proc, cgroup) == 4 * gib
    limits = {"max": 4 * gib, str(2 * gib): 2 * gib, str(8 * gib): 4 * gib}
    for text, limit in limits.items():
        (cgroup / "memory.max").write_text(f"{text}\n")
        assert memory_limit(proc, cgroup) == limit
    # Without a cgroup namespace, the limit of a group above counts too.
    (proc / "self/cgroup").write_text("0::/a.slice/b.scope\n")
    (cgroup / "a.slice/b.scope").mkdir(parents=True)
    (cgroup / "a.slice/memory.max").write_text(f"{gib}\n")
    assert memory_limit(proc, cgroup) == gib
    v1 = tmp_path / "v1"
    (v1 / "memory").mkdir(parents=True)
    limit_file = v1 / "memory/memory.limit_in_bytes"
    for limit, found in ((1 << 62, 4 * gib), (2 * gib, 2 * gib)):
        limit_file.write_text(f"{limit}\n")
        assert memory_limit(proc, v1) == found
    monkeypatch.setattr("hagent_app.machine.config.memory_limit", lambda: 2 * gib)
    assert MachineConfig().held_mib == 170
    assert MachineConfig(held_mib=700).held_mib == 700
    with pytest.raises(ValueError, match="held_mib must be positive"):
        MachineConfig(held_mib=-1)


def test_default_paths_are_inside_a_mount() -> None:
    config = MachineConfig()
    volumes = _volumes()
    for path in (
        config.incus_socket,
        config.pool_dir,
        config.snapshots_dir("hagent-x"),
        str(config.bin_dir),
        str(config.channel_dir("hagent-x")),
    ):
        assert _mount_of(path, volumes) is not None, path


def test_machine_directory_is_writable_and_incus_is_read_only() -> None:
    config = MachineConfig()
    volumes = _volumes()
    root = _mount_of(config.root_dir, volumes)
    assert root is not None
    assert "ro" not in volumes[root][1]
    # "ro" applies only to the top mount of a bind. So the Incus directory
    # must not be a recursive bind: the pool and the tmpfs mounts below it
    # would come in read-write.
    incus = _mount_of(config.incus_socket, volumes)
    assert incus is not None
    assert {"ro", "bind"} <= volumes[incus][1]
    assert "rbind" not in volumes[incus][1]
    # The pool and its snapshots have their own read-only mount.
    for path in (config.pool_dir, config.snapshots_dir("hagent-x")):
        mount = _mount_of(path, volumes)
        assert mount is not None, path
        assert mount != incus, path
        assert "ro" in volumes[mount][1], path


def test_no_mount_propagates_from_the_host() -> None:
    """A mount that propagates into the container after its start comes in
    read-write, also below a read-only mount."""
    for _, options in _volumes().values():
        assert not options & {"shared", "rshared", "slave", "rslave"}


def test_socket_comes_from_a_directory_mount() -> None:
    """A bind of the socket file keeps the old socket after a restart of
    incus.socket, so the mount must be a parent directory."""
    config = MachineConfig()
    volumes = _volumes()
    assert config.incus_socket not in volumes


def test_the_unit_has_files_for_all_connections_of_the_egress() -> None:
    """2 files for each connection that the proxy serves, 1 for each one that
    waits for its refusal, here for 100 machines in a loop. The rest of the app
    keeps more than half of the files."""
    text = (REPO / "deploy/standalone/hagent.container").read_text()
    found = re.search(r"^PodmanArgs=--ulimit=nofile=(\d+):(\d+)$", text, re.MULTILINE)
    assert found is not None
    soft, hard = int(found[1]), int(found[2])
    limits = EgressLimits()
    served = limits.all_connections + 100 * limits.reserved
    assert hard >= soft > 2 * (2 * served + 100 * 2 * limits.connections)


@pytest.mark.parametrize(
    "name",
    [
        "etc/systemd/system/hagent-agent.service",
        "etc/systemd/system/service.d/10-hagent-env.conf",
        "etc/profile.d/hagent.sh",
    ],
)
def test_the_image_files_load_the_env_file_of_the_new_layout(name: str) -> None:
    """TASK-256: the env file is in /hagent/run, not in /opt/hagent."""
    text = (IMAGE_FILES / name).read_text()
    assert "/hagent/run/env" in text
    assert "/opt/hagent" not in text
