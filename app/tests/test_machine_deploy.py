"""The machine drop-in of the standalone install agrees with the machine
settings (TASK-210.12).

Incus reads each path that the app sends as a host path. So each default
host path of ``MachineConfig`` must be inside a mount of the drop-in that
has the same path in the container as on the host.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from hagent_app.machine.config import MachineConfig

REPO = Path(__file__).resolve().parents[2]
DROP_IN = REPO / "deploy/machine/hagent.container.d-machine.conf"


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


def test_default_paths_are_inside_a_mount() -> None:
    config = MachineConfig()
    volumes = _volumes()
    for path in (
        config.incus_socket,
        config.pool_dir,
        config.snapshots_dir("hagent-x"),
        str(config.opt_dir),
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
