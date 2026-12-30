"""The machines of an export on a new host (TASK-293.20).

``python -m hagent_app.backup restore`` writes the root file system of each
machine into ``RESTORE_DIR`` of the data folder:

- ``<agent>.tar.gz``: the root file system (``export.py``).
- ``<agent>.json``: its SHA-256 and the bytes of its files. For a machine that is
  not in the export, only the reason: ``{"missing": "..."}``.
- ``<agent>.image``: the ID of its image in Incus. The app writes it before the
  import, so that a new start of the app finds the image again.

Before the first start of the agent, the app makes an image of the file and makes
the machine from the image. After the first good start it removes both: they hold
the private data of the machine. Until then the machine can still go away, because
Incus can take back a create that fails late. A fault stops the start, and the file
stays. The app does not take the published image then, because the agent would lose
its files with no word. The same applies when one of the files is missing, when the
app cannot look for them, and when the export does not hold the machine. A person then
restores another export, or moves the files of the agent away to start with a new
machine.

The app never waits for one of the files and follows no link: ``_open``.

The metadata of the image comes from the app (``metadata_tar``), without
templates: a template would write ``/etc/hosts`` of the machine again.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import stat
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

import aiohttp

from hagent_app.backup.machines import RESTORE_DIR
from hagent_app.machine.images import (
    KEEP_FREE_BYTES,
    MIB,
    Image,
    ImageError,
    metadata_tar,
    size_mib,
)
from hagent_app.machine.incus import IncusError

if TYPE_CHECKING:
    from hagent_app.machine.incus import IncusClient

__all__ = ["RESTORE_DIR", "MachineRestores"]

_LOG = logging.getLogger(__name__)

# The time limit of the import and of the create. Incus unpacks the file in one
# of the two.
RESTORE_SECONDS = 4 * 3600.0
_CHUNK = 1024 * 1024
# The limit of ``.json`` and ``.image``.
_MAX_FACTS = 64 * 1024
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")


def _failed(message: str) -> ImageError:
    return ImageError(
        "restore_failed", f"cannot make the machine from its export: {message}"
    )


class MachineRestores:
    """The files that wait in ``folder``. ``pool_dir``: the pool of the
    machines, as the app sees it."""

    def __init__(self, incus: IncusClient, folder: Path, pool_dir: Path) -> None:
        self._incus = incus
        self._folder = folder
        self._pool_dir = pool_dir
        self._unused: set[str] = set()

    def _file(self, agent_id: str, kind: str) -> Path:
        return self._folder / f"{agent_id}.{kind}"

    async def waiting(self, agent_id: str) -> bool:
        """True when a restore left a file for the machine of the agent. Raise
        ``OSError`` when the app cannot know."""
        return await asyncio.to_thread(self._waits, agent_id)

    def _waits(self, agent_id: str) -> bool:
        folder = _status(self._folder)
        if folder is None:
            return False
        if not stat.S_ISDIR(folder.st_mode):
            msg = f"{self._folder} is not a folder"
            raise NotADirectoryError(msg)
        files = (self._file(agent_id, kind) for kind in ("json", "tar.gz"))
        return any(_status(file) is not None for file in files)

    async def image(self, agent_id: str) -> Image | None:
        """The image for the new machine of the agent, or ``None`` when no file
        waits for it. Raise ``ImageError``."""
        try:
            if not await self.waiting(agent_id):
                return None
            return await self._image(agent_id)
        except (IncusError, aiohttp.ClientError, OSError, TimeoutError) as err:
            raise _failed(str(err) or type(err).__name__) from err

    async def _image(self, agent_id: str) -> Image:
        path = self._file(agent_id, "tar.gz")
        facts = await asyncio.to_thread(_facts, self._file(agent_id, "json"))
        found = await asyncio.to_thread(_status, path)
        if found is None or not stat.S_ISREG(found.st_mode):
            msg = f"{path} is {'missing' if found is None else 'not a file'}"
            raise _failed(msg)
        # A file of a wrong kind stops the start now, and not after the import.
        await asyncio.to_thread(self._fingerprint, agent_id)
        metadata = metadata_tar(facts["sha256"], restored=True)
        sha256, fingerprint = await asyncio.to_thread(_hash, path, metadata)
        if sha256 != facts["sha256"]:
            msg = "the file is damaged. Copy the export and restore it again"
            raise _failed(msg)
        image = Image(fingerprint, facts["data"], RESTORE_SECONDS)
        there = await self._incus.own_image(fingerprint)
        if not there:
            await asyncio.to_thread(self._check_space, facts["data"])
        # Also for an image of an earlier restore: ``finish`` then removes it.
        await asyncio.to_thread(
            _replace, self._file(agent_id, "image"), fingerprint.encode()
        )
        if there:
            return image
        _LOG.info("importing the machine of agent %s from its export", agent_id)
        await self._incus.import_image(metadata, path, fingerprint, RESTORE_SECONDS)
        return image

    def _check_space(self, data: int) -> None:
        if not self._pool_dir.is_dir():
            return
        free = shutil.disk_usage(self._pool_dir).free
        need = size_mib(data) * MIB + KEEP_FREE_BYTES
        if free < need:
            msg = f"the pool has {free // MIB} MiB free, and it needs {need // MIB} MiB"
            raise _failed(msg)

    async def finish(self, agent_id: str, machine: str) -> None:
        """The ``machine`` of the agent started. Remove the file and the image that it
        came from. A fault stops nothing: the next start tries again."""
        try:
            await self._finish(agent_id, machine)
        except IncusError, aiohttp.ClientError, OSError, TimeoutError:
            _LOG.exception("cannot remove the restore files of agent %s", agent_id)

    async def _finish(self, agent_id: str, machine: str) -> None:
        fingerprint = await asyncio.to_thread(self._fingerprint, agent_id)
        waits = await self.waiting(agent_id)
        if not waits and fingerprint is None:
            return
        if waits:
            config = (await self._incus.instance(machine)).get("config") or {}
            if fingerprint is None or config.get("volatile.base_image") != fingerprint:
                if agent_id not in self._unused:
                    self._unused.add(agent_id)
                    _LOG.warning(
                        "agent %s had a machine before the restore. The app keeps it"
                        " and does not use %s.*",
                        agent_id,
                        self._folder / agent_id,
                    )
                return
        await self._clear(agent_id, fingerprint)

    async def forget(self, agent_id: str) -> None:
        """The agent is gone: remove its files and its image."""
        try:
            fingerprint = await asyncio.to_thread(self._fingerprint, agent_id)
        except OSError as err:
            _LOG.warning("cannot read the image ID of a restore: %s", err)
            fingerprint = None
        await self._clear(agent_id, fingerprint)

    def _fingerprint(self, agent_id: str) -> str | None:
        try:
            raw = _read(self._file(agent_id, "image"))
        except FileNotFoundError:
            return None
        text = raw.decode("ascii", "replace").strip()
        return text if _FINGERPRINT.fullmatch(text) else None

    async def _clear(self, agent_id: str, fingerprint: str | None) -> None:
        """The file with the ID of the image goes last: with it, the next call
        finds an image that stayed."""

        def remove(*kinds: str) -> None:
            for kind in kinds:
                self._file(agent_id, kind).unlink(missing_ok=True)

        await asyncio.to_thread(remove, "tar.gz", "json")
        if fingerprint is not None and not await self._incus.delete_image(fingerprint):
            _LOG.warning("Incus keeps the image %s of a restore", fingerprint[:12])
        await asyncio.to_thread(remove, "image")


def _status(path: Path) -> os.stat_result | None:
    """``None`` only when nothing has this name. ``Path.is_file`` also says no when
    the app has no access."""
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _open(path: Path) -> IO[bytes]:
    """Open a file to read it. Raise ``OSError`` for a link, a folder, a pipe or a
    device: the open of a pipe would wait for a writer."""
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(path, flags)
    except OSError as err:
        if err.errno == errno.ELOOP:
            msg = f"{path} is not a file"
            raise OSError(msg) from err
        raise
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        msg = f"{path} is not a file"
        raise OSError(msg)
    return os.fdopen(fd, "rb")


def _read(path: Path) -> bytes:
    with _open(path) as file:
        raw = file.read(_MAX_FACTS + 1)
    if len(raw) > _MAX_FACTS:
        msg = f"{path} is too large"
        raise OSError(msg)
    return raw


def _replace(path: Path, data: bytes) -> None:
    """Write the whole file or leave the old one. It follows no link."""
    temp = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _facts(path: Path) -> dict[str, Any]:
    try:
        found = json.loads(_read(path))
        if "missing" in found:
            msg = (
                f"the export does not hold it ({found['missing']}). Restore an export"
                f" that holds it, or move {path} away to start with a new machine"
            )
            raise _failed(msg)
        facts = {"sha256": str(found["sha256"]), "data": int(found["data"])}
    except (
        FileNotFoundError,
        ValueError,
        KeyError,
        TypeError,
        RecursionError,
    ) as err:
        msg = "the file with its facts is missing or damaged. Restore the export again"
        raise _failed(msg) from err
    return facts


def _hash(path: Path, metadata: bytes) -> tuple[str, str]:
    """The SHA-256 of the file, and of the metadata with the file: the ID that
    Incus gives the image."""
    alone, both = hashlib.sha256(), hashlib.sha256(metadata)
    with _open(path) as file:
        while chunk := file.read(_CHUNK):
            alone.update(chunk)
            both.update(chunk)
    return alone.hexdigest(), both.hexdigest()
