"""The allowlist of the outer shell (decision D1 of design-machine).

The app holds the Incus admin socket, which is root on the sandbox host.
So each instance write passes this allowlist before any byte goes to
Incus. Each config key and each device has a validator. A value that the
outer shell does not generate itself fails. Agent input never reaches an
instance config: the outer shell builds every value from its own settings
and the machine name.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from hagent_app.machine.config import IDMAP_SIZE, MachineConfig
from hagent_app.machine.process_commands import SCAN, SNAPSHOT, is_stop

CHANNEL_SOCKET = "hagent.sock"
CHANNEL_TCP = "tcp:127.0.0.1:3180"
ROOT_DEVICE = "root"
# The three mounts below /hagent (design-machine section 3.2, TASK-256). They
# are siblings, so no mount covers another.
HAGENT_PATH = "/hagent"
IPC_DEVICE = "hagent-ipc"
IPC_PATH = "/hagent/ipc"
BIN_DEVICE = "hagent-bin"
BIN_PATH = "/hagent/bin"
RUN_DEVICE = "hagent-run"
RUN_PATH = "/hagent/run"
CHANNEL_DEVICE = "hagent-channel"
# The way to the egress proxy (TASK-210.39).
EGRESS_SOCKET = "egress.sock"
EGRESS_TCP = "tcp:127.0.0.1:3128"
EGRESS_DEVICE = "hagent-egress"
BROKEN_DEVICE = "hagent-broken"
BROKEN_PATH = "/mnt/broken"
MANAGED_KEY = "user.hagent.managed"
NESTING_KEY = "security.nesting"
# The name of a version (an Incus snapshot) that the outer shell makes:
# the reason, the UTC time and a random part (TASK-210.7).
# The full fingerprint of an image: Incus also takes the start of one.
FINGERPRINT = re.compile(r"[0-9a-f]{64}")
SNAPSHOT_NAME = re.compile(
    r"(agent|schedule|definition|broken|operator|export)"
    r"-[0-9]{8}t[0-9]{6}z-[a-z0-9]{6}"
)
AGENT_KEY = "user.hagent.agent_id"
# The install that made or adopted the machine (TASK-292.8). A machine from
# before this key has none.
INSTALLATION_KEY = "user.hagent.installation_id"
# The limits that the app wrote last (TASK-292.22). It tells a new limit of the
# app from a limit that a person changed with Incus.
LIMITS_KEY = "user.hagent.limits"
# The size of the root disk with the reserve of a full disk (TASK-301). The reserve
# is in use while the disk has this size, also when a person set the size before.
RESERVE_KEY = "user.hagent.disk_reserve"
# The wanted limits before and after a decision, or only one of them.
_LIMITS = re.compile(r"\d+MiB \d+% \d+GiB \d+(; \d+MiB \d+% \d+GiB \d+)?")
# The settings of the root disk that a person can add with Incus. The app keeps them
# when it writes another size.
ROOT_SETTING = re.compile(
    r"limits\.(read|write|max)|size\.state|boot\.priority", re.ASCII
)
_ROOT_VALUE = re.compile(r"[0-9A-Za-z.,/ ]{0,64}", re.ASCII)
# A place in the journal of a machine (TASK-210.24).
CURSOR = re.compile(r"s=[0-9a-f]{1,32}(;[a-z]=[0-9a-f]{1,32}){1,8}", re.ASCII)
# The command that the app runs in a machine: the read of its journal
# (``journal.py``). Each argument has one form.
_EXEC = tuple(
    re.compile(form, re.ASCII)
    for form in (
        r"/usr/bin/journalctl",
        r"--no-pager",
        r"--quiet",
        r"--output=json",
        r"--output-fields=MESSAGE,PRIORITY,_SYSTEMD_UNIT",
        r"--priority=(info|warning|err)",
    )
)
# The name of a service of the machine, without ".service".
LOG_UNIT = re.compile(r"[A-Za-z0-9][A-Za-z0-9:_.@\\-]{0,99}", re.ASCII)
_EXEC_PLACE = re.compile(
    r"(--lines=[1-9][0-9]{0,3}\n--since=-[1-9][0-9]{0,3}d\n--reverse"
    rf"|--lines=\+[1-9][0-9]{{0,3}}\n--after-cursor={CURSOR.pattern})"
    rf"(\n_SYSTEMD_UNIT={LOG_UNIT.pattern}\.service){{0,3}}"
    # Also the lines of systemd about these services.
    rf"(\n\+(\nUNIT={LOG_UNIT.pattern}\.service){{1,3}})?",
    re.ASCII,
)


def _btrfs_write_ioctl(number: int) -> int:
    """``_IOW(0x94, number, 4096)``: the btrfs ioctl ``number`` with the
    argument of 4096 bytes (``btrfs_ioctl_vol_args`` and its ``_v2``)."""
    return (1 << 30) | (4096 << 16) | (0x94 << 8) | number


# The four ioctls of btrfs that make a subvolume or a snapshot (TASK-210.43):
# ``SNAP_CREATE``, ``SUBVOL_CREATE``, ``SNAP_CREATE_V2`` and
# ``SUBVOL_CREATE_V2``. A new subvolume gets its own qgroup with no limit, so
# its data does not count against the disk limit of the machine.
SUBVOLUME_IOCTLS = tuple(_btrfs_write_ioctl(n) for n in (1, 14, 23, 24))
_LOW_32_BITS = 0xFFFFFFFF


def _seccomp() -> str:
    """The ``raw.seccomp`` text (design-machine section 6). It replaces the
    whole policy of Incus, so it starts with the lines of the Incus 6.0
    default policy for an unprivileged container. Then it refuses the
    subvolume ioctls with ``EPERM``. The compare uses only the low 32 bits:
    the kernel ignores the high bits of the ioctl number, so a plain compare
    of 64 bits lets a changed number through. ``[all]`` covers each ABI of
    the host (also i386)."""
    lines = [
        "2",
        "denylist",
        "[all]",
        "reject_force_umount  # comment this to allow umount -f;  not recommended",
        "[all]",
        "kexec_load errno 38",
        "open_by_handle_at errno 38",
        "init_module errno 38",
        "finit_module errno 38",
        "delete_module errno 38",
    ]
    lines += [
        f"ioctl errno 1 [1,{n},SCMP_CMP_MASKED_EQ,{_LOW_32_BITS}]"
        for n in SUBVOLUME_IOCTLS
    ]
    return "\n".join(lines) + "\n"


RAW_SECCOMP = _seccomp()


class ForbiddenConfigError(ValueError):
    """An instance write that the allowlist refuses. No request went to
    Incus."""


@dataclass(frozen=True, slots=True)
class MachinePaths:
    """The host paths and values that one machine may use."""

    machine: str
    channel_dir: str
    # The host source of ``/hagent/bin``: one folder for all machines.
    bin_dir: str
    pool: str
    # The host directory of the snapshots of the machine (TASK-210.7).
    snapshots_dir: str = ""
    # The host source of ``/hagent/run`` (TASK-210.21, TASK-256).
    meta_dir: str = ""
    # The two sources of an app before TASK-259. This app only recognises them.
    former_bin_dir: str = ""
    former_meta_dir: str = ""

    @property
    def channel_socket(self) -> str:
        return f"{self.channel_dir}/{CHANNEL_SOCKET}"

    @property
    def egress_socket(self) -> str:
        return f"{self.channel_dir}/{EGRESS_SOCKET}"

    def former_raw_lxc(self) -> str:
        """The ``raw.lxc`` text of an app before TASK-259: the channel
        directory at ``/hagent/ipc``. The app only recognises this text. It
        removes it at the next start of the machine, and never writes it."""
        return (
            f"lxc.mount.entry = {self.channel_dir} hagent/ipc none "
            "bind,ro,optional,create=dir 0 0\n"
        )


def paths_for(config: MachineConfig, machine: str) -> MachinePaths:
    """The paths of ``machine`` under ``config``."""
    return MachinePaths(
        machine=machine,
        channel_dir=str(config.channel_dir(machine)),
        bin_dir=str(config.bin_dir),
        pool=config.pool,
        snapshots_dir=config.snapshots_dir(machine),
        meta_dir=str(config.meta_dir(machine)),
        former_bin_dir=str(config.former_bin_dir),
        former_meta_dir=str(config.former_metas_dir / machine),
    )


# The lines of systemd about the services that lost a process to a memory kill
# (TASK-301). The ID is SD_MESSAGE_UNIT_OUT_OF_MEMORY of systemd. No part changes.
OOM_COMMAND = (
    "/usr/bin/journalctl",
    "--no-pager",
    "--quiet",
    "--output=json",
    "--output-fields=MESSAGE",
    "--lines=200",
    "--since=-1d",
    "--reverse",
    "_PID=1",
    "MESSAGE_ID=fe6faa94e7774663a0da52717891d8ef",
)


def check_exec(command: Sequence[str]) -> None:
    """Refuse each command but journal reads and the fixed process commands."""
    if tuple(command) in (OOM_COMMAND, SCAN, SNAPSHOT) or is_stop(command):
        return
    fixed = command[: len(_EXEC)]
    if (
        len(fixed) != len(_EXEC)
        or not all(
            form.fullmatch(part) for form, part in zip(_EXEC, fixed, strict=True)
        )
        or not _EXEC_PLACE.fullmatch("\n".join(command[len(_EXEC) :]))
    ):
        msg = "the app does not run this command in a machine"
        raise ForbiddenConfigError(msg)


# The one command of the terminal of the operator (TASK-258): a login shell,
# so that it loads /hagent/run/env. The operator types into it, the app sends
# no command of its own.
TERMINAL_COMMAND = ("/usr/bin/bash", "--login")


def check_terminal(command: Sequence[str]) -> None:
    """Refuse each command but the login shell of the terminal. The terminal
    has its own check: ``check_exec`` never takes an interactive shell."""
    if tuple(command) != TERMINAL_COMMAND:
        msg = "the app opens no other terminal in a machine"
        raise ForbiddenConfigError(msg)


type Check = Callable[[str, MachinePaths, MachineConfig], bool]

_INT = re.compile(r"[1-9][0-9]{0,12}")
_AGENT_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _idmap_base(value: str, _: MachinePaths, config: MachineConfig) -> bool:
    if not _INT.fullmatch(value):
        return False
    base = int(value)
    offset = base - config.idmap_base_first
    return (
        offset >= 0
        and offset % IDMAP_SIZE == 0
        and offset // IDMAP_SIZE < config.idmap_slots
    )


# Each config key that the outer shell may write, with its check.
CONFIG_KEYS: Mapping[str, Check] = {
    "limits.memory": lambda v, _p, _c: (
        re.fullmatch(r"[1-9][0-9]{0,7}MiB", v) is not None
    ),
    "limits.cpu.allowance": lambda v, _p, _c: (
        re.fullmatch(r"[1-9][0-9]{0,4}ms/100ms", v) is not None
    ),
    "limits.processes": lambda v, _p, _c: _INT.fullmatch(v) is not None,
    "security.idmap.isolated": lambda v, _p, _c: v == "true",
    "security.idmap.base": _idmap_base,
    # An empty value removes the key. A machine has no ``raw.lxc`` (TASK-259).
    "raw.lxc": lambda v, _p, _c: v == "",
    "raw.seccomp": lambda v, _p, _c: v == RAW_SECCOMP,
    "boot.autostart": lambda v, _p, _c: v == "false",
    # No /dev/incus in the machine: it shows the devices (host paths) and
    # the user keys, and the machine has no need for it.
    "security.guestapi": lambda v, _p, _c: v == "false",
    # Only a host that needs it (``machine.nesting``).
    NESTING_KEY: lambda v, _p, c: c.nesting and v == "true",
    MANAGED_KEY: lambda v, _p, _c: v == "true",
    AGENT_KEY: lambda v, _p, _c: _AGENT_ID.fullmatch(v) is not None,
    INSTALLATION_KEY: lambda v, _p, c: v == c.installation_id,
    LIMITS_KEY: lambda v, _p, _c: _LIMITS.fullmatch(v) is not None,
    RESERVE_KEY: lambda v, _p, _c: re.fullmatch(r"[1-9][0-9]{0,15}B", v) is not None,
}


def _root(device: Mapping[str, Any], paths: MachinePaths) -> bool:
    size = device.get("size", "")
    more = device.keys() - {"type", "path", "pool", "size"}
    return (
        device.keys() >= {"type", "path", "pool", "size"}
        and all(
            ROOT_SETTING.fullmatch(key) is not None
            and isinstance(device[key], str)
            and _ROOT_VALUE.fullmatch(device[key]) is not None
            for key in more
        )
        and device["type"] == "disk"
        and device["path"] == "/"
        and device["pool"] == paths.pool
        and isinstance(size, str)
        and re.fullmatch(r"[1-9][0-9]{0,15}B", size) is not None
    )


def _folder_device(source: str, path: str) -> dict[str, str]:
    """A read-only view of a folder of host root.

    This is the only form that a machine gets (TASK-259): the kernel locks the
    read-only flag, and host root owns the files. Do not add an option here."""
    return {"type": "disk", "source": source, "path": path, "readonly": "true"}


def ipc_device(paths: MachinePaths) -> dict[str, str]:
    """The channel directory of this machine at ``/hagent/ipc``. A socket on a
    read-only mount still accepts connections."""
    return _folder_device(paths.channel_dir, IPC_PATH)


def _ipc(device: Mapping[str, Any], paths: MachinePaths) -> bool:
    """Only the channel directory of this machine, read-only."""
    return dict(device) == ipc_device(paths)


def bin_device(paths: MachinePaths) -> dict[str, str]:
    """The read-only disk device of the tools of the app at ``/hagent/bin``.
    Each machine has the same source."""
    return _folder_device(paths.bin_dir, BIN_PATH)


def _bin(device: Mapping[str, Any], paths: MachinePaths) -> bool:
    return bool(paths.bin_dir) and dict(device) == bin_device(paths)


def run_device(paths: MachinePaths) -> dict[str, str]:
    """The read-only disk device of the runtime files of this machine at
    ``/hagent/run``: the metadata of design-machine section 3.6 and the env
    file."""
    return _folder_device(paths.meta_dir, RUN_PATH)


def _run(device: Mapping[str, Any], paths: MachinePaths) -> bool:
    """Only the directory of this machine, read-only, at ``/hagent/run``."""
    return bool(paths.meta_dir) and dict(device) == run_device(paths)


def folder_devices(paths: MachinePaths) -> dict[str, dict[str, str]]:
    """The three devices below ``/hagent``. A start that fails leaves them out
    in this order. ``/hagent/run`` holds the env file, so it goes last."""
    return {
        BIN_DEVICE: bin_device(paths),
        IPC_DEVICE: ipc_device(paths),
        RUN_DEVICE: run_device(paths),
    }


def is_former_device(name: str, device: Mapping[str, Any], paths: MachinePaths) -> bool:
    """True for a device of an app before TASK-259: ``/hagent/bin`` or
    ``/hagent/run`` in its former form. A machine can have it until its next
    start. The app never adds it."""
    former = {
        BIN_DEVICE: _folder_device(paths.former_bin_dir, BIN_PATH),
        RUN_DEVICE: _folder_device(paths.former_meta_dir, RUN_PATH),
    }
    return name in former and dict(device) == {**former[name], "shift": "true"}


def _channel(device: Mapping[str, Any], paths: MachinePaths) -> bool:
    return dict(device) == {
        "type": "proxy",
        "bind": "instance",
        "listen": CHANNEL_TCP,
        "connect": f"unix:{paths.channel_socket}",
    }


def egress_device(paths: MachinePaths) -> dict[str, str]:
    """The proxy device from the loopback of this machine to its own egress
    socket (design-machine section 10)."""
    return {
        "type": "proxy",
        "bind": "instance",
        "listen": EGRESS_TCP,
        "connect": f"unix:{paths.egress_socket}",
    }


def _egress(device: Mapping[str, Any], paths: MachinePaths) -> bool:
    """Only the egress socket of this machine."""
    return dict(device) == egress_device(paths)


# The modes of the ports that the outer shell forwards (TASK-210.5,
# TASK-210.6), and the port range of section 8. ``ports.py`` holds the same
# rules for the declaration; the allowlist checks them again before Incus.
# A machine has one port of each mode in ``SINGLE_PORT_MODES``: its device
# and its socket carry the mode. A port of another mode carries the mode and
# the port name. The mode ``agui`` is removed (TASK-210.16): the outer shell
# only removes its device (``RETIRED_DEVICES``).
SINGLE_PORT_MODES = ("mcp", "a2a")
NAMED_PORT_MODES = ("ui", "api", "webhook")
PORT_MODES = (*SINGLE_PORT_MODES, *NAMED_PORT_MODES)
RETIRED_PORT_MODES = ("agui",)
PORT_DEVICE_PREFIX = "hagent-port-"
_PORT_TCP = re.compile(r"tcp:127\.0\.0\.1:([1-9][0-9]{3,4})")
# The key of a port: its mode, or its mode and its name.
_PORT_KEY = re.compile(r"(?:mcp|a2a|(?:ui|api|webhook)-[a-z0-9-]{1,32})")


def port_key(mode: str, name: str) -> str:
    """The key of a port: the part of its device name and of its socket name
    after the prefix."""
    return mode if mode in SINGLE_PORT_MODES else f"{mode}-{name}"


def port_device_name(key: str) -> str:
    """The name of the Incus proxy device of the port with ``key``."""
    return f"{PORT_DEVICE_PREFIX}{key}"


def port_socket_name(key: str) -> str:
    """The file name of the host socket of the port with ``key``."""
    return f"port-{key}.sock"


def is_port_device(name: str) -> bool:
    """True for the name of a port device of a mode that the outer shell
    forwards now."""
    key = name.removeprefix(PORT_DEVICE_PREFIX)
    return name.startswith(PORT_DEVICE_PREFIX) and bool(_PORT_KEY.fullmatch(key))


def _port(key: str) -> Callable[[Mapping[str, Any], MachinePaths], bool]:
    """The check of the proxy device of the port with ``key``: it listens on
    its own socket in the host directory of the machine (``bind=host``)
    and connects to a TCP port on the loopback of the machine. Nothing
    else: no other host path, no host address, no other target, and no
    owner or mode of the socket."""

    def check(device: Mapping[str, Any], paths: MachinePaths) -> bool:
        if set(device) != {"type", "bind", "listen", "connect"}:
            return False
        connect = device.get("connect")
        found = _PORT_TCP.fullmatch(connect) if isinstance(connect, str) else None
        if found is None:
            return False
        port = int(found.group(1))
        return (
            device["type"] == "proxy"
            and device["bind"] == "host"
            and device["listen"] == f"unix:{paths.channel_dir}/{port_socket_name(key)}"
            and 1024 <= port <= 65535  # noqa: PLR2004 - section 8
            and port not in {3128, 3180}
        )

    return check


def extra_device_check(
    name: str,
) -> Callable[[Mapping[str, Any], MachinePaths], bool] | None:
    """The check of a device that a patch may add and that the outer shell
    may remove again (TASK-210.7): a port device or the broken version. A
    create never has them. ``None`` for each other name."""
    if name == BROKEN_DEVICE:
        return _broken
    if is_port_device(name):
        return _port(name.removeprefix(PORT_DEVICE_PREFIX))
    return None


def broken_device(paths: MachinePaths, snapshot: str) -> dict[str, str]:
    """The read-only disk device of the broken version ``snapshot`` at
    ``/mnt/broken``. ``shift=true`` gives the files their owners in the
    machine (spike section 4, decision D1)."""
    return {
        "type": "disk",
        "source": f"{paths.snapshots_dir}/{snapshot}/rootfs",
        "path": BROKEN_PATH,
        "readonly": "true",
        "shift": "true",
    }


def broken_snapshot(device: Mapping[str, Any]) -> str | None:
    """The snapshot name in the source of a ``/mnt/broken`` device."""
    source = device.get("source")
    if not isinstance(source, str) or not source.endswith("/rootfs"):
        return None
    name = source.removesuffix("/rootfs").rsplit("/", 1)[-1]
    return name if SNAPSHOT_NAME.fullmatch(name) else None


def _broken(device: Mapping[str, Any], paths: MachinePaths) -> bool:
    """Only a snapshot of this machine, read-only, at ``/mnt/broken``."""
    name = broken_snapshot(device)
    return (
        bool(paths.snapshots_dir)
        and name is not None
        and dict(device) == broken_device(paths, name)
    )


# Each device that the outer shell may add, by name, with its check. Every
# other device name or type (nic, unix-char, unix-block, gpu, usb, pci,
# infiniband, tpm and other disks or proxies) fails.
DEVICES: Mapping[str, Callable[[Mapping[str, Any], MachinePaths], bool]] = {
    ROOT_DEVICE: _root,
    IPC_DEVICE: _ipc,
    BIN_DEVICE: _bin,
    RUN_DEVICE: _run,
    CHANNEL_DEVICE: _channel,
    EGRESS_DEVICE: _egress,
}
# The devices of removed port modes: the outer shell removes them at the
# start of a machine, and never adds them.
RETIRED_DEVICES: Mapping[str, Callable[[Mapping[str, Any], MachinePaths], bool]] = {
    port_device_name(mode): _port(mode) for mode in RETIRED_PORT_MODES
}


# The other forms of a limit that a person can set in Incus. Only a revert writes them,
# and only the value that the machine had directly before it.
_SHARE = r"[1-9][0-9]?%|100%"
HAND_SET = {
    "limits.memory": re.compile(rf"[1-9][0-9]{{0,15}}B|{_SHARE}"),
    "limits.cpu.allowance": re.compile(
        rf"[1-9][0-9]{{0,4}}ms/[1-9][0-9]{{0,4}}ms|{_SHARE}"
    ),
}


def _hand_set(key: str, value: str, kept: Mapping[str, str]) -> bool:
    form = HAND_SET.get(key)
    return form is not None and kept.get(key) == value and bool(form.fullmatch(value))


def check_config(
    config: Mapping[str, Any],
    paths: MachinePaths,
    settings: MachineConfig,
    kept: Mapping[str, str] | None = None,
) -> None:
    """Raise ``ForbiddenConfigError`` unless each key and value passes. ``kept`` holds
    the limits from before a revert: they can also have a form of ``HAND_SET``."""
    for key, value in config.items():
        check = CONFIG_KEYS.get(key)
        if check is None:
            msg = f"config key {key!r} is not on the allowlist"
            raise ForbiddenConfigError(msg)
        if not isinstance(value, str) or not (
            check(value, paths, settings) or _hand_set(key, value, kept or {})
        ):
            msg = f"config value of {key!r} is not allowed"
            raise ForbiddenConfigError(msg)


def check_devices(devices: Mapping[str, Any], paths: MachinePaths) -> None:
    """Raise ``ForbiddenConfigError`` unless each device passes."""
    for name, device in devices.items():
        check = DEVICES.get(name) or extra_device_check(name)
        if check is None:
            msg = f"device {name!r} is not on the allowlist"
            raise ForbiddenConfigError(msg)
        if not isinstance(device, Mapping) or not check(device, paths):
            msg = f"device {name!r} is not allowed"
            raise ForbiddenConfigError(msg)


def old_mount(data: Mapping[str, Any]) -> str | None:
    """Return the retired mount of an instance or snapshot, if any.

    Only a mount target counts. A comment or a source path can mention
    run/hagent without mounting anything there.
    """
    devices = data.get("devices") or {}
    for name in ("hagent-opt", "hagent-meta"):
        if name in devices:
            return name
    raw = (data.get("config") or {}).get("raw.lxc", "")
    if isinstance(raw, str) and re.search(
        r"(?m)^[ \t]*lxc\.mount\.entry[ \t]*=[ \t]*\S+[ \t]+/?run/hagent/?(?=[ \t]|$)",
        raw,
    ):
        return "raw.lxc"
    return None


def check_create(
    body: Mapping[str, Any], paths: MachinePaths, settings: MachineConfig, image: str
) -> None:
    """Check the body of an instance create. ``image`` is the fingerprint of the
    image of the agent. Raise ``ForbiddenConfigError``."""
    allowed = {"name", "type", "source", "profiles", "config", "devices"}
    extra = set(body) - allowed
    if extra:
        msg = f"instance fields not allowed: {sorted(extra)}"
        raise ForbiddenConfigError(msg)
    if body.get("name") != paths.machine:
        msg = "the instance name is not the machine name"
        raise ForbiddenConfigError(msg)
    if body.get("type") != "container":
        msg = "only containers are allowed (decision D2)"
        raise ForbiddenConfigError(msg)
    source = {"type": "image", "fingerprint": image}
    if not FINGERPRINT.fullmatch(image) or body.get("source") != source:
        msg = "the instance source is not the machine image"
        raise ForbiddenConfigError(msg)
    # No profile: a NIC in a profile would reach each machine.
    if body.get("profiles") != []:
        msg = "a machine takes no profile"
        raise ForbiddenConfigError(msg)
    config = body.get("config", {})
    check_config(config, paths, settings)
    # Defence in depth: a create sets each key, so no machine starts without
    # its limits, its isolated idmap or the hagent keys. A new disk has no reserve.
    left_out = {RESERVE_KEY} if settings.nesting else {RESERVE_KEY, NESTING_KEY}
    if not isinstance(config, Mapping) or set(config) != set(CONFIG_KEYS) - left_out:
        msg = "a machine needs exactly the config keys of the outer shell"
        raise ForbiddenConfigError(msg)
    devices = body.get("devices", {})
    check_devices(devices, paths)
    if set(devices) != set(DEVICES):
        msg = "a machine needs exactly the devices of the outer shell"
        raise ForbiddenConfigError(msg)


def check_patch(
    body: Mapping[str, Any],
    paths: MachinePaths,
    settings: MachineConfig,
    kept: Mapping[str, str] | None = None,
) -> None:
    """Check the body of an instance patch. Raise ``ForbiddenConfigError``.
    ``kept``: see ``check_config``."""
    extra = set(body) - {"config", "devices"}
    if extra:
        msg = f"instance fields not allowed: {sorted(extra)}"
        raise ForbiddenConfigError(msg)
    check_config(body.get("config", {}), paths, settings, kept)
    check_devices(body.get("devices", {}), paths)
