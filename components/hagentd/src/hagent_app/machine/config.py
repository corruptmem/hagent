"""The settings of the machine harness (the ``machine`` section of
``options.json``, TASK-210.3).

The values are install settings. The limits are runaway limits only
(design-machine section 6): the budget is the guardrail.

Host paths: Incus runs on the sandbox host, and the app runs in a Podman
container. Incus reads ``root_dir`` as a host path (disk sources, proxy
connect paths, ``raw.lxc`` mounts). So the app container must mount
``root_dir`` at the same path as on the host.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from hagent_app.common.host_memory import memory_limit
from hagent_app.machine.bodies import MAX_TOTAL_BYTES, MIB
from hagent_app.skills.fetch import FetchError, parse_origin

# A host path that goes into a ``raw.lxc`` mount entry and into device
# values. Only these characters, so that no value can add an entry.
SAFE_PATH = re.compile(r"/[A-Za-z0-9/_.-]+")
# The size of the isolated user ID range of one machine (Incus default).
IDMAP_SIZE = 65536

# The default of ``held_mib``: a line through two values of the second review of
# TASK-210.31, 512 MiB for a host with 4 GiB and 128 to 192 MiB for 2 GiB. A
# sixth of the memory above 1 GiB gives 512 and 170. The real peak of the app is
# higher than this count (design-machine section 18.6). The 1 GiB also holds the
# parsed body of the JSON worker: about 400 MiB for the worst model call. One
# exists at a time, and it is not in the count.
MIN_HELD_MIB = 128
MAX_HELD_MIB = MAX_TOTAL_BYTES // MIB
_HELD_FROM_MIB = 1024
_HELD_PART = 6


def default_held_mib(memory: int | None) -> int:
    """The default of ``held_mib`` for a host with ``memory`` bytes. The
    minimum still takes one model call of 32 MiB with no text that grows, next
    to the open WebSocket connections of its agent. An unknown memory gives the
    minimum."""
    free = 0 if memory is None else memory // MIB - _HELD_FROM_MIB
    return min(max(free // _HELD_PART, MIN_HELD_MIB), MAX_HELD_MIB)


@dataclass(frozen=True, slots=True)
class MachineConfig:
    """The ``machine`` section of ``options.json``.

    - ``incus_socket``: the Incus admin socket (decision D1).
    - ``project``: the Incus project of the machines.
    - ``pool``: the storage pool of the machines (decision D3: btrfs).
    - ``image``: not in use since TASK-264.2: a new agent names its image. The
      key stays, so that an old ``options.json`` still loads.
    - ``image_origins``: the origins (``http://192.0.2.5:8080``) of machine
      images that can use http and a private address. The image is code that
      runs as root in each new machine, so the list is only here and in no
      setting of the UI. The default is empty: https and public addresses only.
    - ``image_size_mib``: the smallest disk space of an image. The btrfs quota
      counts the shared image data, so the root disk gets this size on top
      of the disk limit. A larger image gets its own size (``images.py``).
      A machine from before TASK-264.2 has this size.
    - ``root_dir``: the host directory of the machine files: ``tools/`` (the
      source of ``/hagent/bin`` of each machine), ``channels/<machine>/``
      (the host endpoint of each machine, at ``/hagent/ipc``) and
      ``run/<machine>/`` (the source of ``/hagent/run`` of each machine).
    - ``name_prefix``: the prefix of each machine name.
    - ``idmap_base_first``: the host user ID of the first pinned idmap
      base. Each machine gets a range of 65536 from there. The default is
      far above the ranges that Incus gives to isolated containers without
      a pinned base (from the start of the ``root`` range of
      ``/etc/subuid``, in steps of 65536).
    - ``subuid_file``: a read-only copy of the ``/etc/subuid`` of the
      sandbox host in the app container, or empty. When it is set, the
      availability check makes sure that the hagent range lies inside the
      ``root`` range of the file.
    - ``idmap_slots``: the number of ranges.
    - ``memory_mib``, ``cpu_percent``, ``processes``, ``disk_gib``: the
      default limits of a machine (design-machine section 6).
    - ``disk_reserve_mib``: the reserve that the outer shell adds to the
      root disk of a full machine while the host switch ``quota_override``
      is off (``pool.py``). With the switch, no machine needs it.
    - ``nesting``: a new machine gets ``security.nesting``. An Ubuntu host needs
      it: its AppArmor rules stop systemd in a machine without it. With it, root in
      the machine can start containers of its own. The default is off.
    - ``timeout_seconds``: the time limit of one Incus operation.
    - ``origin_host``: the address that the sandbox origins listen on
      (design-machine section 9). The default listens on each address.
    - ``origin_port_first``, ``origin_port_last``: the range of the
      listener ports of the sandbox origins, one port for each machine
      agent (TASK-210.5).
    - ``pool_dir``: the host path of the pool. The default is
      ``/var/lib/incus/storage-pools/<pool>``. Incus keeps the snapshots
      of a machine below ``containers-snapshots/``. The ``/mnt/broken``
      device takes its source from there, and the export reads it
      (TASK-210.7).
    - ``version_cap_gib``: the version disk cap of a machine: the sum of
      the exclusive sizes of its versions (design-machine section 6).
    - ``versions_scheduled``, ``versions_agent``: the number of scheduled
      and agent versions that retention keeps.
    - ``versions_definition``: the number of definition-change versions that
      retention keeps (TASK-237). The cap never removes one, so without a
      count, many changes in 30 days fill the cap, and each save then fails
      with ``too_large``. The default 50 is far above legitimate use: an
      operator saves a few definition changes on a busy day. 50 versions of
      120 MiB use 5.9 GiB, so they leave room below the default cap of
      10 GiB for the newest scheduled and agent versions.
    - ``versions_operator``: the number of versions of the operator that
      retention keeps (TASK-293.9). The cap never removes one.
    - ``version_days``: the days that a definition-change version and a
      broken version stay.
    - ``version_agent_saves``: the agent saves in one day (runaway limit).
    - ``version_schedule_hours``: the time between two scheduled versions.
    - ``invocation_seconds``: the deadline of an ``invocation`` inbox item,
      5 to 600 (design-machine section 7.1, TASK-210.16).
    - ``file_mib``, ``agent_files_gib``, ``install_files_gib``,
      ``agent_uploads_per_hour``: the limits of the attachments
      (design-machine section 5.7.8, TASK-210.16).
    - ``held_mib``: the memory that the open channel requests of all agents
      hold together (design-machine section 18.6, TASK-210.31). The default
      0 calculates it from the memory of the host (``default_held_mib``).
    - ``egress_day_gib``: the web traffic of one machine in a budget day, both
      directions together (design-machine section 10, TASK-210.39).
    - ``installation_id``: no option. The app sets the ID of this install
      (``check.own_config``), and each machine carries it (TASK-292.8).
    """

    incus_socket: str = "/var/lib/incus/unix.socket"
    project: str = "default"
    pool: str = "machines"
    image: str = ""
    image_origins: Sequence[str] = ()
    image_size_mib: int = 512
    root_dir: str = "/var/lib/hagent-machines"
    name_prefix: str = "hagent-"
    idmap_base_first: int = 500_000_000
    idmap_slots: int = 1000
    subuid_file: str = ""
    memory_mib: int = 1024
    cpu_percent: int = 100
    processes: int = 2000
    disk_gib: int = 10
    disk_reserve_mib: int = 64
    nesting: bool = False
    timeout_seconds: float = 120.0
    origin_host: str = "0.0.0.0"  # noqa: S104 - the address guard applies
    origin_port_first: int = 18000
    origin_port_last: int = 18999
    pool_dir: str = ""
    version_cap_gib: int = 10
    versions_scheduled: int = 14
    versions_agent: int = 20
    versions_definition: int = 50
    versions_operator: int = 10
    version_days: int = 30
    version_agent_saves: int = 60
    version_schedule_hours: int = 24
    invocation_seconds: int = 60
    file_mib: int = 25
    agent_files_gib: int = 1
    install_files_gib: int = 10
    agent_uploads_per_hour: int = 120
    held_mib: int = 0
    egress_day_gib: int = 1
    installation_id: str = ""

    def __post_init__(self) -> None:
        if self.idmap_end > 2**32 - 1:
            msg = "machine.idmap_base_first + idmap_slots * 65536 is above 2^32 - 1"
            raise ValueError(msg)
        if not self.held_mib:
            object.__setattr__(self, "held_mib", default_held_mib(memory_limit()))
        if not SAFE_PATH.fullmatch(self.root_dir):
            msg = f"machine.root_dir is not a safe absolute path: {self.root_dir!r}"
            raise ValueError(msg)
        if isinstance(self.image_origins, str):
            msg = "machine.image_origins must be a list of origins"
            raise ValueError(msg)  # noqa: TRY004 - as each other bad option
        try:
            origins = tuple(parse_origin(o) for o in self.image_origins)
        except FetchError as err:
            msg = f"machine.image_origins: {err.message}"
            raise ValueError(msg) from None
        object.__setattr__(self, "image_origins", origins)
        if not self.pool_dir:
            # The default follows the pool name (review N1).
            object.__setattr__(
                self, "pool_dir", f"/var/lib/incus/storage-pools/{self.pool}"
            )
        if not SAFE_PATH.fullmatch(self.pool_dir):
            msg = f"machine.pool_dir is not a safe absolute path: {self.pool_dir!r}"
            raise ValueError(msg)
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,15}", self.name_prefix):
            msg = "machine.name_prefix must match [a-z][a-z0-9-]{0,15}"
            raise ValueError(msg)
        if not 1024 <= self.origin_port_first <= self.origin_port_last <= 65535:  # noqa: PLR2004
            msg = "machine.origin_port_first and origin_port_last: 1024 to 65535"
            raise ValueError(msg)
        for name in (
            "image_size_mib",
            "idmap_base_first",
            "idmap_slots",
            "memory_mib",
            "cpu_percent",
            "processes",
            "disk_gib",
            "disk_reserve_mib",
            "version_cap_gib",
            "versions_scheduled",
            "versions_agent",
            "versions_definition",
            "versions_operator",
            "version_days",
            "version_agent_saves",
            "version_schedule_hours",
            "file_mib",
            "agent_files_gib",
            "install_files_gib",
            "agent_uploads_per_hour",
            "held_mib",
            "egress_day_gib",
        ):
            if getattr(self, name) <= 0:
                msg = f"machine.{name} must be positive"
                raise ValueError(msg)

        if not 5 <= self.invocation_seconds <= 600:  # noqa: PLR2004
            msg = "machine.invocation_seconds must be 5 to 600"
            raise ValueError(msg)

    @property
    def idmap_end(self) -> int:
        """The first host user ID after the hagent idmap range."""
        return self.idmap_base_first + self.idmap_slots * IDMAP_SIZE

    @property
    def bin_dir(self) -> Path:
        """The host source of ``/hagent/bin``: one folder for all machines."""
        return Path(self.root_dir) / "tools"

    @property
    def former_bin_dir(self) -> Path:
        """The source of ``/hagent/bin`` of an app before TASK-259. This app never
        reads or writes it. A saved version of that time names it, so it stays."""
        return Path(self.root_dir) / "bin"

    @property
    def channels_dir(self) -> Path:
        """The parent of the host endpoint directories."""
        return Path(self.root_dir) / "channels"

    @property
    def metas_dir(self) -> Path:
        """The parent of the metadata directories (TASK-210.21)."""
        return Path(self.root_dir) / "run"

    @property
    def former_metas_dir(self) -> Path:
        """The parent of the metadata directories of an app before TASK-259. The
        rule of ``former_bin_dir`` is true here too."""
        return Path(self.root_dir) / "meta"

    def meta_dir(self, machine: str) -> Path:
        """The host source of ``/hagent/run`` of ``machine``."""
        return self.metas_dir / machine

    def channel_dir(self, machine: str) -> Path:
        """The host endpoint directory of ``machine``."""
        return self.channels_dir / machine

    @property
    def version_cap_bytes(self) -> int:
        return self.version_cap_gib * 1024**3

    def _storage_name(self, machine: str) -> str:
        """Incus puts the project in the name of an instance of another
        project."""
        return machine if self.project == "default" else f"{self.project}_{machine}"

    def snapshots_dir(self, machine: str) -> str:
        """The host directory of the snapshots of ``machine``."""
        return f"{self.pool_dir}/containers-snapshots/{self._storage_name(machine)}"

    def volume_dir(self, machine: str) -> str:
        """The host path of the volume of ``machine``."""
        return f"{self.pool_dir}/containers/{self._storage_name(machine)}"

    def root_size_bytes(
        self,
        *,
        reserve: bool = False,
        disk_gib: int | None = None,
        image_mib: int | None = None,
    ) -> int:
        """The root disk size: the disk limit (``disk_gib`` of one agent, else
        the setting), the image (``image_mib`` of one agent, at least the
        setting) and, after a full-disk event, the reserve."""
        mib = (disk_gib or self.disk_gib) * 1024
        mib += max(image_mib or 0, self.image_size_mib)
        if reserve:
            mib += self.disk_reserve_mib
        return mib * 1024 * 1024
