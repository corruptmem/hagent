"""A newer release of its template, as a branch for an agent that exists (TASK-299.3,
design-machine section 21.13).

A **template** is the program in ``/srv/agent`` of a machine image. A **release** is the
first commit of this repository in an image: the clean files of one version, with the
subject ``Start from <source> <version>``. The publisher puts it beside the image, as a
git bundle (``SUFFIX``).

The operator chooses the image for new agents. When it has a newer release than an agent
started from, the app puts the branch ``template/<version>`` into the origin of the
agent. Its commit has the files of the release. Its parents are the last offer and the
release that the agent started from. So git finds the clean old files, and a merge keeps
the changes of the agent.

Rules:

- The image must come from the place that the image of the agent came from: only the tag
  of the release can differ.
- The app never changes a file of the machine. The agent merges, or deletes the branch.
  The app offers a release one time.
- A bundle is untrusted. git checks it with the limits of a push, and it is only data
  for the agent, as each other branch.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from hagent_app.common.threads import run_to_end
from hagent_app.machine.mirror import MAIN, MIB, MirrorError
from hagent_app.machine.origin import (
    OFFERED,
    TEMPLATES,
    TOLD,
    OriginError,
    Origins,
    Refs,
    of_template,
)
from hagent_app.repos.push import Revision
from hagent_app.repos.store import LOCAL, GitStore, StoreGit, home_of, url_of
from hagent_app.repos.wire import HEADS, ZERO, name_problem
from hagent_app.skills.fetch import FetchError, HttpFetcher, HttpStatusError

_LOG = logging.getLogger(__name__)

# The end of the address of the bundle of an image.
SUFFIX: Final = ".template.bundle"
MAX_BUNDLE_BYTES: Final = 32 * MIB
DOWNLOAD_SECONDS: Final = 120.0
KEEP_FREE_BYTES: Final = 512 * MIB
# The time to the next look at the address of the image.
AGAIN_SECONDS: Final = 24 * 3600.0
RETRY_SECONDS: Final = 3600.0
# The first commits of ``main`` that the app looks at. A merge can bring more than one.
MAX_ROOTS: Final = 20
_SUBJECT = re.compile(r"Start from (\S{1,200}) (\S{1,100})")
_TAG = re.compile(r"/releases/(?:download/[^/]+|latest/download)/")
_PINNED = re.compile(r"/releases/download/[^/]+/")
_WHO: Final = "hagent"
_MAIL: Final = "template@hagent.invalid"


@dataclass(frozen=True, slots=True)
class Release:
    commit: str
    # The seconds of its commit date. The build sets it, so it orders the releases.
    time: int
    source: str
    version: str


def place_of(address: str) -> str:
    """The address of an image with no tag of a GitHub release."""
    return _TAG.sub("/releases/*/", address)


class TemplateReleases:
    """The releases for the agents of one install. ``image`` gives the address of the
    image for new agents. ``started`` gives the address that an agent started from, and
    the file of its release, or ``None``. ``folder`` is a work folder of the app."""

    def __init__(
        self,
        origins: Origins,
        fetcher: HttpFetcher,
        folder: Path,
        *,
        image: Callable[[], str],
        started: Callable[[str], Awaitable[tuple[str, str] | None]],
    ) -> None:
        self._origins = origins
        self._fetcher = fetcher
        self._folder = folder
        self._image = image
        self._started = started
        self._git = StoreGit(origins.limits.git)
        self._store = GitStore(origins.limits, folder)
        self._lock = asyncio.Lock()
        # By address: the release or ``None``, and the time of the next look.
        self._found: dict[str, tuple[Release | None, float]] = {}
        # The release that the app compared with a repository.
        self._done: dict[str, str] = {}

    @property
    def _repo(self) -> Path:
        return self._folder / "releases.git"

    async def newest(self, agent_id: str, key: str) -> Release | None:
        """The release that the app did not compare with this repository yet. It can
        need a download, so the caller holds no lock."""
        address = self._image()
        started = await self._started(agent_id) if address else None
        if (
            started is None
            or place_of(address) != place_of(started[0])
            # The same tag: the agent started from this release.
            or (address == started[1] and _PINNED.search(address))
        ):
            return None
        async with self._lock:
            release, again = self._found.get(address, (None, 0.0))
            if time.monotonic() >= again:
                release, wait = await self._download(address, release)
                self._found[address] = release, time.monotonic() + wait
        if release is None or self._done.get(key) == release.commit:
            return None
        return release

    async def _download(
        self, address: str, last: Release | None
    ) -> tuple[Release | None, float]:
        """The release of an image, and the time to the next look."""
        ref = f"{HEADS}{hashlib.sha256(address.encode()).hexdigest()[:16]}"
        path = self._folder / "template.bundle"
        try:
            await run_to_end(self._ready, path)
            await self._fetcher.save(address + SUFFIX, path, keep_free=KEEP_FREE_BYTES)
            await self._store.init(self._repo)
            await self._store.move(
                self._repo,
                await self._store.fetch(
                    self._git,
                    self._repo,
                    str(path.absolute()),
                    f"+{MAIN}:{ref}",
                    # Not ``LOCAL``: git must check these objects.
                    options=("protocol.file.allow=always",),
                ),
            )
            commit = (await self._store.refs(self._repo, HEADS))[ref]
            return await self._release(self._repo, commit), AGAIN_SECONDS
        except HttpStatusError as err:
            # An image with no bundle, for example one of another publisher.
            _LOG.info("no template beside the image: the server said %s", err.status)
            return last, AGAIN_SECONDS
        except (FetchError, MirrorError, KeyError, OSError) as err:
            _LOG.warning("cannot read the template of the image: %s", err)
            return last, RETRY_SECONDS
        finally:
            await run_to_end(lambda: path.unlink(missing_ok=True))

    def _ready(self, path: Path) -> None:
        self._folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.unlink(missing_ok=True)

    async def _release(self, repo: Path, commit: str) -> Release | None:
        """The release that a commit is, or ``None``."""
        out = await self._git.run(
            home_of(repo), repo, "log", "-1", "--format=%ct %s", commit, "--"
        )
        date, _, subject = out.decode("utf-8", "replace").rstrip("\n").partition(" ")
        found = _SUBJECT.fullmatch(subject)
        if found is None:
            return None
        return Release(commit, int(date), found[1], found[2])

    # ------------------------------------------------------------ the offer

    async def offer(self, key: str, revision: Revision, release: Release) -> None:
        """Put the branch into the origin, when the release is newer than what the agent
        has. The caller holds the lock of the repository. Raise ``MirrorError`` or
        ``OriginError``."""
        origins, repo = self._origins, self._origins.repo(key)
        if not (repo / "HEAD").is_file():
            return
        refs = await origins.refs(repo)
        if (main := refs.heads.get("main")) is None:
            return
        parents = await self._parents(repo, main, refs.offered, release.source)
        if parents and release.time > max(p.time for p in parents):
            version = _short(release)
            branch = f"{TEMPLATES}/{version}"
            if name_problem(branch) is not None:
                raise OriginError("git_failed", f"a bad version: {version!r}")
            commit = await self._commit(repo, release, version, parents)
            await origins.move(key, revision, _moves(refs, branch, commit))
        self._done[key] = release.commit

    async def _parents(
        self, repo: Path, main: str, offered: str | None, source: str
    ) -> list[Release]:
        """The last offer, and each release of this source in ``main``."""
        found = [] if offered is None else [await self._release(repo, offered)]
        out = await self._git.run(
            home_of(repo), repo, "rev-list", "--max-parents=0", main, "--"
        )
        roots = out.decode().split()[:MAX_ROOTS]
        if offered is not None:
            reached = self._origins.store.reached
            roots = [r for r in roots if not await reached(repo, r, offered)]
        found += [await self._release(repo, root) for root in roots]
        return [r for r in found if r is not None and r.source == source]

    async def _commit(
        self, repo: Path, release: Release, version: str, parents: list[Release]
    ) -> str:
        """The files of the release, after the releases that the agent has."""
        origins = self._origins
        await origins.store.unlock(repo)
        # The objects only: no ref moves.
        await origins.store.fetch(
            self._git,
            repo,
            url_of(self._repo),
            f"+{HEADS}*:refs/hagent/releases/*",
            options=LOCAL,
        )
        # The same dates give the same commit for each agent with the same parents.
        date = f"@{release.time} +0000"
        who = {
            f"GIT_{role}_{name}": value
            for role in ("AUTHOR", "COMMITTER")
            for name, value in (("NAME", _WHO), ("EMAIL", _MAIL), ("DATE", date))
        }
        out = await self._git.run(
            home_of(repo),
            repo,
            "commit-tree",
            *(part for p in parents for part in ("-p", p.commit)),
            "-m",
            f"Start from {release.source} {release.version}",
            "-m",
            f"The files of the release {version}, for git merge. See image/UPDATE.md.",
            f"{release.commit}^{{tree}}",
            env=who,
        )
        return out.decode().strip()

    async def view(self, key: str) -> dict[str, Any] | None:
        """The last offer, for the page of the operator."""
        repo = self._origins.repo(key)
        if not (repo / "HEAD").is_file():
            return None
        refs = await self._origins.refs(repo)
        if refs.offered is None:
            return None
        release, main = await self._release(repo, refs.offered), refs.heads.get("main")
        if release is None or main is None:
            return None
        taken = await self._origins.store.reached(repo, refs.offered, main)
        open_ = any(of_template(b) for b in refs.heads)
        return {
            "version": _short(release),
            "state": "taken" if taken else "offered" if open_ else "refused",
        }


def _short(release: Release) -> str:
    """The version with no name of its template: ``default-template-v1.3.0``."""
    return release.version.removeprefix(release.source.rpartition("/")[2] + "-")


def _moves(refs: Refs, branch: str, commit: str) -> list[tuple[str, str, str]]:
    """One offer at a time: a new one has the files of the older one, or newer ones."""
    old = [b for b in refs.heads if of_template(b) and b != branch]
    return [
        *((HEADS + b, refs.heads[b], ZERO) for b in old),
        *((TOLD + b, refs.told[b], ZERO) for b in old if b in refs.told),
        (HEADS + branch, refs.heads.get(branch, ZERO), commit),
        (OFFERED, refs.offered or ZERO, commit),
    ]
