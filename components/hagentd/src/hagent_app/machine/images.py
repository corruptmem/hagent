"""The machine images of new agents (TASK-264.2, design-machine section 19).

An **image** is the root file system that a new machine starts from. A
release publishes it as one file, with a second file that holds its SHA-256. A
third file can hold its manifest (``manifest.py``): its skills and its settings.
``Images`` finds the release, downloads the file, checks it and imports it
into Incus.

The file is untrusted:

- the download takes only https and public addresses, and it has a size limit
  and a time limit (``skills/fetch.py``). It goes to the disk as it comes. The
  option ``machine.image_origins`` permits http and private addresses for the
  origins that it names, and for no other;
- the SHA-256 must be the one that the person saw. A hash from the same server
  protects against a damaged file only, not against a bad publisher;
- ``image_tar.py`` reads the file in its own process and unpacks nothing;
- the manifest in the file must be the one that the release showed;
- the metadata of the image comes only from this module. Incus gets it as a
  separate file, so no template or property of the download has an effect.

One lock covers an import, the write of the agent row and the clean-up. So
the clean-up never removes an image between its import and its first agent.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import io
import json
import logging
import re
import secrets
import sqlite3
import sys
import tarfile
from collections.abc import AsyncIterator, Collection
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import aiohttp

from hagent_app.common.threads import run_to_end
from hagent_app.machine import image_tar
from hagent_app.machine import manifest as manifests
from hagent_app.machine.incus import (
    IMAGE_MARK,
    IMAGE_PROPERTY,
    IMAGE_SHA256,
    IncusClient,
    IncusError,
)
from hagent_app.machine.manifest import ManifestError
from hagent_app.skills.fetch import FetchError, HttpFetcher, HttpStatusError

if TYPE_CHECKING:
    from hagent_app.machine.manifest import Manifest
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

# The work folder of the downloads, in the data folder.
WORK_DIR = "machine-images"
# The version of the contract between hagent and an image. A new machine needs
# exactly this one (``IMAGE_VERSION`` in /etc/hagent-image).
CONTRACT = 12
MIB = 1024 * 1024
MAX_FILE_BYTES = 1024 * MIB
# About 5 Mbit/s for the published image. The person waits for the create.
DOWNLOAD_SECONDS = 900.0
MAX_HASH_FILE_BYTES = 4096
# The answers of a server for a file that it does not have. A store of files can
# answer 403 for it. An error here cannot hide a manifest: the import compares.
_NO_FILE = frozenset({403, 404, 410})
# Incus writes the file up to two more times, as a rule on the same disk.
KEEP_FREE_BYTES = 2048 * MIB
INSPECT_SECONDS = 300.0
# The part of the disk that btrfs needs on top of the size of the files.
SIZE_MARGIN = 1.05
# Incus can still finish an import after the time limit of the app.
IMPORT_AGE = timedelta(hours=1)
# Incus needs a creation date. A fixed one gives each import of a file the
# same fingerprint.
CREATED = 1_798_156_800

_HASH = re.compile(r"([0-9a-f]{64})(?:[ \t]+\*?[^\s]{1,255})?\s*")
SHA256 = re.compile(r"[0-9a-f]{64}")
_RELEASE = re.compile(r"/releases/download/([A-Za-z0-9][A-Za-z0-9._+-]{0,99})/[^/]+$")


class ImageError(Exception):
    """An image that hagent does not take, or a step that failed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Source:
    """One published file. ``address`` is what the person or the setting gave,
    ``url`` is the file of this release. ``manifest`` has the bytes of its
    manifest, or ``None`` when it has none."""

    address: str
    url: str
    release: str | None
    sha256: str
    manifest: bytes | None = None

    def to_data(self) -> dict[str, Any]:
        """The facts for the API, with the checked manifest and its hash. The page
        names the hash in the create."""
        data = asdict(self)
        raw, found = data.pop("manifest"), known(self.manifest)
        return {
            **data,
            "manifest": None if found is None else found.to_data(),
            "manifest_sha256": manifest_hash(raw),
        }


@dataclass(frozen=True, slots=True)
class Image:
    """An image in Incus. ``size``: the bytes of its unpacked files. ``seconds``:
    the time limit of a create, or ``None`` for the one of each Incus call.
    ``manifest``: the bytes of the manifest in the image, empty for an image with no
    manifest, or ``None`` when an older hagent imported it and did not look."""

    fingerprint: str
    size: int
    seconds: float | None = None
    manifest: bytes | None = None


@dataclass(frozen=True, slots=True)
class AgentImage:
    """The image that a machine agent started from."""

    source: Source
    size: int
    created_at: str

    def to_data(self) -> dict[str, Any]:
        return {**self.source.to_data(), "created_at": self.created_at}


def manifest_hash(raw: bytes | None) -> str | None:
    return None if raw is None else hashlib.sha256(raw).hexdigest()


def known(raw: bytes | None) -> Manifest | None:
    """The manifest in ``raw``, or ``None`` with no manifest. The bytes of a copied
    image can come with no check. A bad one counts as none."""
    if not raw:
        return None
    try:
        return manifests.parse(raw)
    except ManifestError as err:
        _LOG.warning("a machine image has a bad manifest: %s", err)
        return None


def size_mib(size: int) -> int:
    """The disk space of an image with ``size`` bytes of files."""
    return -(-int(size * SIZE_MARGIN) // MIB)


def metadata_tar(sha256: str, *, restored: bool = False) -> bytes:
    """The metadata of the image of the file ``sha256``. Each byte comes from
    hagent. The templates give the machine its host name. A ``restored`` machine
    (``restores.py``) has its own files already, so it gets no template."""
    when = ["create", "copy"]
    metadata: dict[str, Any] = {
        "architecture": "x86_64",
        "creation_date": CREATED,
        "properties": {
            "description": f"hagent machine image {sha256[:12]}",
            "os": "hagent image",
            "release": sha256[:12],
            "architecture": "x86_64",
            IMAGE_PROPERTY: str(CONTRACT),
            IMAGE_SHA256: sha256,
            IMAGE_MARK: "true",
        },
        "templates": {
            "/etc/hostname": {"when": when, "template": "hostname.tpl"},
            "/etc/hosts": {"when": when, "template": "hosts.tpl"},
        },
    }
    if restored:
        del metadata["templates"]
        del metadata["properties"][IMAGE_PROPERTY]
        metadata["properties"]["description"] = f"hagent restore {sha256[:12]}"
    files = {
        # JSON is YAML too.
        "metadata.yaml": json.dumps(metadata, indent=1) + "\n",
        "templates/hostname.tpl": "{{ instance.name }}\n",
        "templates/hosts.tpl": (
            "127.0.0.1\tlocalhost\n"
            "127.0.1.1\t{{ instance.name }}\n"
            "::1\tlocalhost ip6-localhost ip6-loopback\n"
        ),
    }
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        folder = tarfile.TarInfo("templates")
        folder.type, folder.mode, folder.mtime = tarfile.DIRTYPE, 0o755, CREATED
        tar.addfile(folder)
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), 0o644, CREATED
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def _fetch_error(err: FetchError, what: str) -> ImageError:
    if isinstance(err, HttpStatusError):
        return ImageError("fetch_failed", f"{what}: the server answered {err.status}")
    return ImageError(err.code, f"{what}: {err}")


def insert_agent(
    conn: sqlite3.Connection, agent_id: str, source: Source, image: Image
) -> None:
    """The image row of a new agent, in the transaction of its create."""
    conn.execute(
        "INSERT INTO machine_agent_images"
        " (agent_id, address, url, release, sha256, size, created_at, manifest)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            agent_id,
            source.address,
            source.url,
            source.release,
            source.sha256,
            image.size,
            datetime.now(UTC).isoformat(),
            image.manifest or source.manifest,
        ),
    )


def _unread(image: Image, source: Source) -> bool:
    """True when an older hagent imported the image and did not read its manifest,
    and the release has one. The app then reads the file again."""
    return image.manifest is None and source.manifest is not None


def _same_manifest(found: bytes | None, source: Source) -> None:
    """Refuse an image with another manifest than the one of its release. The page
    showed that one to the person."""
    if found is None or found == (source.manifest or b""):
        return
    if source.manifest is None:
        msg = (
            "the image has a manifest, but its release does not show it (the file"
            f" {manifests.SUFFIX} next to the image is missing)"
        )
    elif not found:
        msg = "the release shows a manifest, but the image has none"
    else:
        msg = "the manifest in the image is not the one that its release shows"
    raise ImageError("manifest_mismatch", msg)


class Images:
    """The images of one install. ``work`` is the folder of the downloads."""

    def __init__(
        self,
        db: Database,
        incus: IncusClient,
        work: Path,
        fetcher: HttpFetcher | None = None,
        *,
        origins: Collection[str] = (),
    ) -> None:
        self._db = db
        self._incus = incus
        self._work = work
        self.fetcher = fetcher or HttpFetcher(
            max_bytes=MAX_FILE_BYTES, timeout=DOWNLOAD_SECONDS, origins=origins
        )
        self._lock = asyncio.Lock()
        # The unpacked size of the image of each agent with a record. The
        # root disk of a machine needs it (``size_mib_of``).
        self._sizes: dict[str, int] = {}
        # The manifest of the image of each agent that has one.
        self._manifests: dict[str, bytes] = {}

    # ------------------------------------------------------------ reads

    async def load(self) -> None:
        """Read the sizes, and remove the files that a killed app left."""
        rows = await self._db.run(
            lambda c: c.execute(
                "SELECT agent_id, size, manifest FROM machine_agent_images"
            ).fetchall()
        )
        self._sizes = {r["agent_id"]: r["size"] for r in rows}
        self._manifests = {r["agent_id"]: r["manifest"] for r in rows if r["manifest"]}

        def clean() -> None:
            self._work.mkdir(mode=0o700, parents=True, exist_ok=True)
            for path in self._work.glob("*.tar.xz"):
                path.unlink()

        await asyncio.to_thread(clean)

    def size_mib_of(self, agent_id: str) -> int | None:
        """The disk space of the image of the agent, or ``None`` for an agent
        with no record: an agent from before TASK-264.2."""
        size = self._sizes.get(agent_id)
        return None if size is None else size_mib(size)

    def manifest_of(self, agent_id: str) -> Manifest | None:
        """The manifest of the image that the agent started from."""
        return known(self._manifests.get(agent_id))

    async def record(self, agent_id: str) -> AgentImage | None:
        row = await self._db.run(
            lambda c: c.execute(
                "SELECT * FROM machine_agent_images WHERE agent_id = ?", (agent_id,)
            ).fetchone()
        )
        if row is None:
            return None
        source = Source(
            row["address"],
            row["url"],
            row["release"],
            row["sha256"],
            row["manifest"] or None,
        )
        return AgentImage(source, row["size"], row["created_at"])

    async def resolve(self, address: str) -> Source:
        """The release that ``address`` gives now. The app reads only the small
        files with the hash and the manifest. The request or a same-host redirect
        can name the release. Keep that address so that the image, the hash and the
        manifest come from the same release."""
        address = address.strip()
        parts = urlsplit(address)
        if parts.query or parts.fragment or not parts.path.strip("/"):
            msg = "the image address must be the https address of a file"
            raise ImageError("invalid_url", msg)
        try:
            found = await self.fetcher.get(
                address + ".sha256", max_bytes=MAX_HASH_FILE_BYTES
            )
        except FetchError as err:
            raise _fetch_error(err, "cannot read the hash of the image") from err
        hashed = _HASH.fullmatch(found.data.decode("ascii", "replace"))
        if hashed is None:
            msg = "the file with the hash of the image has no SHA-256"
            raise ImageError("no_hash", msg)
        # The first hop is the hash request itself. A tagged GitHub address
        # can redirect straight to the temporary address of the asset.
        url, name = address, None
        for hop in found.hops:
            at = urlsplit(hop)
            release = _RELEASE.search(at.path)
            if release is not None and at.netloc == parts.netloc:
                url, name = hop.removesuffix(".sha256"), release.group(1)
                break
        return Source(address, url, name, hashed.group(1), await self._manifest(url))

    async def _manifest(self, url: str) -> bytes | None:
        """The manifest of the release of the image at ``url``, after the check, or
        ``None`` when the release has none."""
        what = "cannot read the manifest of the image"
        try:
            found = await self.fetcher.get(
                url + manifests.SUFFIX, max_bytes=manifests.MAX_BYTES
            )
        except HttpStatusError as err:
            if err.status in _NO_FILE:
                return None
            raise _fetch_error(err, what) from err
        except FetchError as err:
            raise _fetch_error(err, what) from err
        try:
            manifests.parse(found.data)
        except ManifestError as err:
            msg = (
                "This image cannot be used: its list of skills and settings is not"
                " valid. Ask the maker of the image, or use the default image."
                f" The cause: {err}"
            )
            raise ImageError("manifest_invalid", msg) from err
        return found.data

    async def imported(self, source: Source) -> bool:
        """True when a create needs no download."""
        found = await self._ready(source.sha256)
        return found is not None and not _unread(found, source)

    async def of_agent(self, agent_id: str) -> Image:
        """The image for the new machine of ``agent_id``. It downloads the
        pinned file again when Incus lost the image, for example after a
        restore on another host. An agent with no record is older than
        TASK-264.2 and its machine is gone: another image could not replace
        what was in it, so this is an error."""
        found = await self.record(agent_id)
        if found is None:
            msg = (
                "the machine of this agent is missing, and the agent names no"
                " image. Create a new agent, or a copy of this one"
            )
            raise ImageError("image_unknown", msg)
        ready = await self._ready(found.source.sha256)
        if ready is not None:
            return ready
        async with self.hold(found.source) as image:
            return image

    # ----------------------------------------------------------- writes

    @contextlib.asynccontextmanager
    async def hold(
        self, source: Source, *, shown: bool = False
    ) -> AsyncIterator[Image]:
        """The image of ``source``, after a download when Incus has none. The
        clean-up waits until the block ends, so the caller writes the row of
        its agent in the block.

        ``shown``: ``source`` is from ``resolve``, so its manifest is the one that
        the release shows. The image must then have the same manifest."""
        async with self._lock:
            found = await self._ready(source.sha256)
            if found is None or _unread(found, source):
                found = await self._import(source, shown=shown)
            elif shown:
                _same_manifest(found.manifest, source)
            yield found

    def created(self, agent_id: str, source: Source, image: Image) -> None:
        """The row of the agent is in the database."""
        self._sizes[agent_id] = image.size
        if manifest := image.manifest or source.manifest:
            self._manifests[agent_id] = manifest

    def forget(self, agent_id: str) -> None:
        self._sizes.pop(agent_id, None)
        self._manifests.pop(agent_id, None)

    async def _ready(self, sha256: str) -> Image | None:
        rows = await self._db.run(
            lambda c: c.execute(
                "SELECT * FROM machine_images WHERE sha256 = ?"
                " ORDER BY created_at DESC",
                (sha256,),
            ).fetchall()
        )
        for row in rows:
            fingerprint = row["fingerprint"]
            if await self._incus.own_image(fingerprint):
                if row["state"] != "ready":
                    await self._mark(fingerprint, "ready")
                return Image(fingerprint, row["size"], manifest=row["manifest"])
        return None

    async def _mark(self, fingerprint: str, state: str) -> None:
        await self._db.run(
            lambda c: c.execute(
                "UPDATE machine_images SET state = ? WHERE fingerprint = ?",
                (state, fingerprint),
            )
        )

    async def _drop(self, fingerprint: str) -> None:
        await self._db.run(
            lambda c: c.execute(
                "DELETE FROM machine_images WHERE fingerprint = ?", (fingerprint,)
            )
        )

    async def _import(self, source: Source, *, shown: bool) -> Image:
        path = self._work / f"{secrets.token_hex(8)}.tar.xz"
        try:
            return await self._import_file(source, path, shown=shown)
        finally:
            await run_to_end(lambda: path.unlink(missing_ok=True))

    async def _import_file(self, source: Source, path: Path, *, shown: bool) -> Image:
        metadata = metadata_tar(source.sha256)
        _LOG.info("downloading the machine image %s", source.url)
        try:
            saved = await self.fetcher.save(
                source.url, path, prefix=metadata, keep_free=KEEP_FREE_BYTES
            )
        except FetchError as err:
            raise _fetch_error(err, "cannot download the image") from err
        if saved.sha256 != source.sha256:
            msg = (
                f"the image has the SHA-256 {saved.sha256}, not {source.sha256}."
                " The file is damaged or not the one of this release"
            )
            raise ImageError("hash_mismatch", msg)
        size, manifest = await self._inspect(path)
        if shown:
            _same_manifest(manifest, source)
        fingerprint = saved.prefixed
        # An image that is there with no row of this install is not its own. A row
        # is there when Incus ended an earlier import after the time limit.
        there = await self._incus.own_image(fingerprint)
        own = not there or await self._imported_before(fingerprint)
        await self._db.run(
            lambda c: c.execute(
                "INSERT OR REPLACE INTO machine_images"
                " (fingerprint, sha256, size, state, own, created_at, manifest)"
                " VALUES (?, ?, ?, 'importing', ?, ?, ?)",
                (
                    fingerprint,
                    source.sha256,
                    size,
                    int(own),
                    datetime.now(UTC).isoformat(),
                    manifest,
                ),
            )
        )
        if not there:
            await self._send(metadata, path, fingerprint)
        await self._mark(fingerprint, "ready")
        _LOG.info("imported the machine image %s as %s", source.url, fingerprint[:12])
        return Image(fingerprint, size, manifest=manifest)

    async def _imported_before(self, fingerprint: str) -> bool:
        row = await self._db.run(
            lambda c: c.execute(
                "SELECT own FROM machine_images WHERE fingerprint = ?", (fingerprint,)
            ).fetchone()
        )
        return row is not None and bool(row["own"])

    async def _send(self, metadata: bytes, path: Path, fingerprint: str) -> None:
        try:
            await self._incus.import_image(metadata, path, fingerprint)
        except (IncusError, aiohttp.ClientError, OSError, TimeoutError) as err:
            # Incus can go on after a time limit. The row then stays, so that
            # the next create or the clean-up finds the image.
            if isinstance(err, IncusError) and not err.goes_on:
                await self._drop(fingerprint)
            msg = f"Incus did not import the image: {err or type(err).__name__}"
            raise ImageError("import_failed", msg) from err

    async def _inspect(self, path: Path) -> tuple[int, bytes]:
        """Check the content of the file. Return its unpacked size and the bytes of
        its manifest: empty with no manifest."""
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            str(Path(image_tar.__file__)),
            str(path),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env={},
        )
        try:
            async with asyncio.timeout(INSPECT_SECONDS):
                out, _ = await process.communicate()
        except TimeoutError as err:
            msg = "the check of the image took too long"
            raise ImageError("image_refused", msg) from err
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        try:
            found = json.loads(out)
        except ValueError:
            found = {"error": f"the check stopped with code {process.returncode}"}
        if "error" in found:
            raise ImageError(
                "image_refused", f"hagent refuses the image: {found['error']}"
            )
        if found["version"] != CONTRACT:
            msg = (
                f"the image has the contract version {found['version']}. This hagent"
                f" needs version {CONTRACT}"
            )
            raise ImageError("contract_mismatch", msg)
        return int(found["size"]), base64.b64decode(found["manifest"] or "")

    async def clean_up(self) -> None:
        """Remove each image that this install imported and that nothing uses.
        The newest one stays for the next agent. It never waits for an import:
        the next clean-up sees the rest."""
        if self._lock.locked():
            return
        async with self._lock:
            rows, wanted = await self._db.run(
                lambda c: (
                    c.execute(
                        "SELECT * FROM machine_images ORDER BY created_at DESC"
                    ).fetchall(),
                    {
                        r["sha256"]
                        for r in c.execute("SELECT sha256 FROM machine_agent_images")
                    },
                )
            )
            if not rows:
                return
            in_use = {
                (i.get("config") or {}).get("volatile.base_image")
                for i in await self._incus.instances()
            }
            old = (datetime.now(UTC) - IMPORT_AGE).isoformat()
            newest = True
            for row in rows:
                fingerprint = row["fingerprint"]
                if not await self._incus.own_image(fingerprint):
                    if row["state"] == "ready" or row["created_at"] < old:
                        await self._drop(fingerprint)
                    continue
                keep, newest = newest, False
                if (
                    keep
                    or not row["own"]
                    or row["sha256"] in wanted
                    or fingerprint in in_use
                ):
                    continue
                if await self._incus.delete_image(fingerprint):
                    _LOG.info("removed the unused machine image %s", fingerprint[:12])
                    await self._drop(fingerprint)
