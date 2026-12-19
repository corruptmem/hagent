"""The availability check of the machine harness (design-machine section 14).

The app runs the check once at start, before its components start. The
check is synchronous and short: it reads the install type, then makes a
few GET requests on the Incus socket with a short time limit. It runs on
the event loop, about 5 x 3 s in the worst case. That is acceptable at
start only: a later "check again" action must run it in a thread.

A failed check returns ``"<reason code>: <sentence>"``. The harness is then
unavailable: the app binds no machine runtime, and the router refuses each
invocation of a machine agent with ``harness_unavailable``.
"""

from __future__ import annotations

import contextlib
import logging
import os
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import quote

from hagent_app.config import SUPERVISOR_WS_URL, Config, ConfigError
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.incus import probe
from hagent_app.machine.lifecycle import LAYOUT_IMAGE_VERSION, foreign_overlaps

_LOG = logging.getLogger(__name__)

SECTION = "machine"
# The API extensions that the outer shell uses.
REQUIRED_EXTENSIONS = (
    "instances",
    "instance_all_projects",
    "projects",
    "proxy",
    "proxy_unix",
    "container_disk_shift",
    "operation_wait",
)
POOL_DRIVERS = frozenset({"btrfs"})
# The image property with the image version (``deploy/machine/image/build.sh``).
IMAGE_PROPERTY = "hagent.image_version"


def machine_config(config: Config) -> MachineConfig:
    """The ``machine`` section of ``config``."""
    return config.section(SECTION, MachineConfig)


def check(config: Config) -> str | None:
    """Why this install cannot run machines, or ``None`` when it can."""
    if config.ha_url == SUPERVISOR_WS_URL:
        return "app_install: Machines need a standalone install, not an HA app."
    try:
        settings = machine_config(config)
    except (ConfigError, ValueError) as err:
        return f"incus_access: The machine settings are not valid: {err}"
    try:
        return check_incus(settings)
    except OSError as err:
        return f"incus_unreachable: The Incus API stopped answering ({err})."


def check_incus(settings: MachineConfig) -> str | None:  # noqa: PLR0911 - one return per reason
    """The Incus part of the check."""
    sock = settings.incus_socket
    if not Path(sock).exists():
        return f"incus_unreachable: No Incus socket at {sock}."
    try:
        status, server = probe(sock, "/1.0")
    except OSError as err:
        return f"incus_unreachable: The Incus API does not answer on {sock} ({err})."
    meta = _meta(status, server)
    if meta is None:
        return f"incus_unreachable: The Incus API refused the server request on {sock}."
    missing = [
        e for e in REQUIRED_EXTENSIONS if e not in meta.get("api_extensions", [])
    ]
    if missing:
        return (
            f"incus_unreachable: Incus lacks the API extensions {', '.join(missing)}."
        )
    if meta.get("auth") != "trusted":
        return "incus_access: The app is not trusted on the Incus socket."
    project = quote(settings.project)
    if _meta(*probe(sock, f"/1.0/projects/{project}")) is None:
        return f"incus_access: The Incus project {settings.project!r} does not exist."
    pool = _meta(*probe(sock, f"/1.0/storage-pools/{quote(settings.pool)}"))
    if pool is None:
        return f"pool_missing: The storage pool {settings.pool!r} does not exist."
    driver = pool.get("driver")
    if driver not in POOL_DRIVERS:
        return f"pool_driver: The pool {settings.pool!r} uses {driver!r}, not btrfs."
    _warn_root_disk(settings.pool, pool)
    alias = quote(settings.image)
    found = _meta(*probe(sock, f"/1.0/images/aliases/{alias}?project={project}"))
    if found is None:
        return f"image_missing: The image {settings.image!r} is not on the server."
    outdated = _image_outdated(sock, project, settings.image, found)
    if outdated is not None:
        return outdated
    root = Path(settings.root_dir)
    if not root.is_dir() or not os.access(root, os.W_OK):
        return f"client_missing: The machine directory {root} is missing or read-only."
    return _check_idmap(settings)


def _image_outdated(
    sock: str, project: str, alias: str, found: dict[str, Any]
) -> str | None:
    """A new machine needs an image with the /hagent layout (TASK-256): the
    image property ``IMAGE_PROPERTY`` of ``deploy/machine/image/build.sh``
    is at least ``LAYOUT_IMAGE_VERSION``. An image before version 11 has no
    such property."""
    target = quote(str(found.get("target", "")))
    image = _meta(*probe(sock, f"/1.0/images/{target}?project={project}")) or {}
    value = str((image.get("properties") or {}).get(IMAGE_PROPERTY, ""))
    if value.isdigit() and int(value) >= LAYOUT_IMAGE_VERSION:
        return None
    shown = f"version {value}" if value else "no version"
    return (
        f"image_outdated: The image {alias!r} has {shown}. A new machine needs"
        f" version {LAYOUT_IMAGE_VERSION} or later. Import the new image first."
    )


def _check_idmap(settings: MachineConfig) -> str | None:
    """The hagent idmap range: inside the ``root`` range of the host (when
    the app can read the host file), and no isolated instance outside
    hagent in it. Incus does not check a pinned base against the ranges
    of other instances."""
    first, end = settings.idmap_base_first, settings.idmap_end
    if settings.subuid_file:
        ranges = root_subid_ranges(Path(settings.subuid_file))
        if ranges is None:
            return f"incus_access: Cannot read the host file {settings.subuid_file}."
        if not any(start <= first and end <= start + size for start, size in ranges):
            return (
                f"incus_access: The machine idmap range {first} to {end - 1} is "
                f"not inside the root range of {settings.subuid_file}."
            )
    status, body = probe(
        settings.incus_socket, "/1.0/instances?recursion=1&all-projects=true"
    )
    if status != HTTPStatus.OK or not isinstance(body, dict):
        return "incus_access: Incus refused the instance list."
    instances = body.get("metadata") or []
    clash = foreign_overlaps(settings, list(instances))
    if clash:
        names = ", ".join(f"{r.project}/{r.instance}" for r in clash)
        return (
            f"incus_access: The isolated instances {names} use host user IDs "
            f"in the machine idmap range {first} to {end - 1}."
        )
    return None


def root_subid_ranges(path: Path) -> list[tuple[int, int]] | None:
    """The ``root`` ranges of a subuid file, or ``None`` when the file
    cannot be read."""
    try:
        text = path.read_text()
    except OSError:
        return None
    found: list[tuple[int, int]] = []
    for line in text.splitlines():
        parts = line.strip().split(":")
        if len(parts) == 3 and parts[0] in {"root", "0"}:  # noqa: PLR2004
            with contextlib.suppress(ValueError):
                found.append((int(parts[1]), int(parts[2])))
    return found


def _meta(status: int, body: Any) -> dict[str, Any] | None:
    if (
        status != HTTPStatus.OK
        or not isinstance(body, dict)
        or body.get("type") == "error"
    ):
        return None
    meta = body.get("metadata")
    return meta if isinstance(meta, dict) else None


def _warn_root_disk(name: str, pool: dict[str, Any]) -> None:
    """``pool_on_root_disk`` is a warning only (section 14)."""
    source = str(pool.get("config", {}).get("source", ""))
    if source.startswith("/") and not source.startswith("/dev/"):
        _LOG.warning(
            "pool_on_root_disk: the machine pool %r is a file on the host "
            "root disk (%s); use a second virtual disk",
            name,
            source,
        )
