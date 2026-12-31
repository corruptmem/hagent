"""A newer release of its template, as a branch for an agent that exists (TASK-299.3,
design-machine section 21.13).

A **template** is the program in ``/srv/agent`` of a machine image. A **release** is the
first commit of this repository in an image: the clean files of one version, with the
subject ``Start from <source> <version>``. The publisher puts it beside the image, as a
git bundle (``SUFFIX``).

The operator chooses the image for new agents. When it has a newer release than an agent
started from, the app puts the branch ``template/<version>`` into the origin of the
agent. Its commit has the files of the release. Its parents are the newest release in
``main`` and the last offer. So git finds the clean old files, and a merge keeps the
changes of the agent.

Rules:

- The image must come from the place that the image of the agent came from: only the tag
  of the release can differ.
- The app never changes a file of the machine. The agent merges, or deletes the branch.
- ``main`` says what the agent has. The app never offers a release that ``main`` has, or
  that is not newer than each release there and than the last offer.
- The app changes only the branch that it made: ``OFFERED`` keeps its name and commit. A
  branch of the agent stays, and the offer takes another name.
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
    TOLD,
    OriginError,
    Origins,
    Refs,
    clash,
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
# The releases in ``main`` that the app looks at, and the commits that it compares.
MAX_KNOWN: Final = 100
MAX_COMMITS: Final = 50_000
_NAMES: Final = ("template", "hagent-template")
_FORMAT: Final = "%H %T %at %s"
_SUBJECT = re.compile(r"Start from (\S{1,200}) (\S{1,100})")
_TAG = re.compile(r"/releases/(?:download/[^/]+|latest/download)/")
_PINNED = re.compile(r"/releases/download/[^/]+/")
_WHO: Final = "hagent"
_MAIL: Final = "template@hagent.invalid"


@dataclass(frozen=True, slots=True)
class Release:
    commit: str
    tree: str
    # The seconds of its author date. The build sets it, so it orders the releases. A
    # rebase of the agent keeps it.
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
        # The release, ``main`` and the offers of the last comparison of a repository.
        self._done: dict[str, tuple[str, ...]] = {}

    @property
    def _repo(self) -> Path:
        return self._folder / "releases.git"

    async def newest(self, agent_id: str) -> Release | None:
        """The release of the image for new agents, when it can be one for this agent.
        It can need a download, so the caller holds no lock."""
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
            home_of(repo), repo, "log", "-1", f"--format={_FORMAT}", commit, "--"
        )
        return _parse(out.decode("utf-8", "replace").rstrip("\n"))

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
        state = (release.commit, main, *refs.offered.values())
        if self._done.get(key) == state:
            return
        known = await self._known(repo, main, release.source)
        last = [await self._release(repo, c) for c in refs.offered.values()]
        has = [*known, *(r for r in last if r is not None)]
        if (
            known
            and release.time > max(r.time for r in has)
            and not await self._has_files(repo, main, release)
        ):
            branch = _free(refs, _short(release))
            commit = await self._commit(repo, release, [r.commit for r in has])
            await origins.move(key, revision, _moves(refs, branch, commit))
        else:
            # An offer is no such state: a repository that comes again gets it again.
            self._done[key] = state

    async def _known(self, repo: Path, main: str, source: str) -> list[Release]:
        """The releases of this source in the history of ``main``: the first commit of
        the image and the offers that the agent merged."""
        out = await self._git.run(
            home_of(repo),
            repo,
            "log",
            "--fixed-strings",
            f"--grep=Start from {source} ",
            f"--max-count={MAX_KNOWN}",
            f"--format={_FORMAT}",
            main,
            "--",
            max_output=MIB,
        )
        found = map(_parse, out.decode("utf-8", "replace").split("\n"))
        return [r for r in found if r is not None and r.source == source]

    async def _has_files(self, repo: Path, main: str, release: Release) -> bool:
        """A commit of ``main`` has exactly these files, for example without a merge."""
        out = await self._git.run(
            home_of(repo),
            repo,
            "log",
            f"--max-count={MAX_COMMITS}",
            "--format=%T",
            main,
            "--",
            max_output=4 * MIB,
        )
        return release.tree in out.decode().split()

    async def _commit(self, repo: Path, release: Release, has: list[str]) -> str:
        """The files of the release, after the newest of the commits ``has``."""
        origins = self._origins
        out = await self._git.run(
            home_of(repo), repo, "merge-base", "--independent", *has
        )
        parents = out.decode().split()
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
            *(part for p in parents for part in ("-p", p)),
            "-m",
            f"Start from {release.source} {release.version}",
            "-m",
            "The files of this release, for git merge. See image/UPDATE.md.",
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
        main = refs.heads.get("main")
        if not refs.offered or main is None:
            return None
        (commit,) = refs.offered.values()
        if (release := await self._release(repo, commit)) is None:
            return None
        taken = await self._origins.store.reached(repo, commit, main)
        return {
            "version": _short(release),
            "state": "taken" if taken else "offered" if refs.offers else "refused",
        }


def _parse(line: str) -> Release | None:
    """A line of ``_FORMAT``."""
    commit, tree, date, subject = [*line.split(" ", 3), "", "", ""][:4]
    found = _SUBJECT.fullmatch(subject)
    return found and Release(commit, tree, int(date), found[1], found[2])


def _short(release: Release) -> str:
    """The version with no name of its template: ``default-template-v1.3.0``."""
    return release.version.removeprefix(release.source.rpartition("/")[2] + "-")


def _free(refs: Refs, version: str) -> str:
    """A name for the offer that no other branch needs."""
    others = [b for b in (*refs.heads, *refs.remote) if b not in refs.offers]
    for name in _NAMES:
        for end in ("", *(f"-{n}" for n in range(2, 10))):
            branch = f"{name}/{version}{end}"
            if name_problem(branch) is not None:
                raise OriginError("git_failed", f"a bad version: {version!r}")
            if not any(clash(branch, b) for b in others):
                return branch
    raise OriginError("git_failed", "no free name for the branch of the template")


def _moves(refs: Refs, branch: str, commit: str) -> list[tuple[str, str, str]]:
    """One offer at a time: a new one has the files of the older one, or newer ones."""
    now = {HEADS + b: c for b, c in refs.offers.items()}
    now |= {TOLD + b: refs.told[b] for b in refs.offers if b in refs.told}
    now |= {OFFERED + b: c for b, c in refs.offered.items()}
    new = {HEADS + branch: commit, OFFERED + branch: commit}
    return [(r, now.get(r, ZERO), new.get(r, ZERO)) for r in now | new]
