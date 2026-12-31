"""The git repositories behind the proposals (TASK-274.4, design-machine section
21.10). ``proposals.py`` decides; this module only runs git.

Terms:

- **Clean copy** (``main.git``): a bare repository with ``main`` of the mirror and
  nothing else. Each fetch of a program reads it.
- **Store** (``<access ID>.git``): a bare repository with the branches that one
  access pushed. ``refs/proposals/<proposal ID>`` keeps the commit of each open
  proposal.

Rules:

- With protocol v2, ``git upload-pack`` gives each object of a repository whose ID
  the client knows, also one that no ref reaches. The mirror keeps such objects (a
  commit that did not fast-forward). So no program reads the mirror or a store.
- No store has an ``alternates`` file. A git step borrows the objects of the clean
  copy only when the caller says so (``borrow``). So a push can never use an object
  of another program or a hidden commit of the mirror, and the push of a program with
  no permission ``read`` uses no object of ``main`` either.
- Each git process runs with the settings and the limits of ``MirrorGit``: no hooks,
  no inherited configuration, ``fsck`` on, a memory limit, a time limit and a kill of
  its process group.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from hagent_app.backup.gate import GIT_WRITES
from hagent_app.common.threads import run_to_end
from hagent_app.machine.mirror import _FETCH_OPTIONS, MAIN, MirrorError, _size
from hagent_app.repos.store import GitStore, ServeLimits, home_of, url_of

KEPT: Final = "refs/proposals/"
_MAIN_DIR: Final = "main.git"
_NEW_DIR: Final = "main.new.git"
_STORE = re.compile(r"([0-9a-f]{32})\.git")
_TITLE_CHARS: Final = 300


@dataclass(frozen=True, slots=True)
class StoreLimits(ServeLimits):
    """The runaway limits of the proposals."""

    open_of_access: int = 20
    open_of_agent: int = 100


class Stores(GitStore):
    """The clean copies and the stores under ``root``: one folder for each agent
    and repository. The caller holds the lock of the repository for each step that
    writes."""

    def __init__(self, root: Path, limits: StoreLimits | None = None) -> None:
        # git reads these paths in URLs and from other folders.
        self.root = root.absolute()
        super().__init__(limits or StoreLimits(), self.work, (KEPT,))

    # ------------------------------------------------------------ folders

    def folder(self, agent_id: str, name: str) -> Path:
        return self.root / agent_id / name

    def main(self, agent_id: str, name: str) -> Path:
        return self.folder(agent_id, name) / _MAIN_DIR

    def store(self, agent_id: str, name: str, access_id: str) -> Path:
        return self.folder(agent_id, name) / f"{access_id}.git"

    @property
    def work(self) -> Path:
        """The bodies and the bundles of the open requests. No agent ID starts with
        a dot."""
        return self.root / ".work"

    def prepare(self) -> None:
        """At start: no file of the last run stays in ``work``."""
        shutil.rmtree(self.work, ignore_errors=True)
        self.work.mkdir(parents=True, exist_ok=True)

    def folders(self) -> list[tuple[str, str]]:
        """The agent and the repository of each folder."""
        return [
            (agent.name, repo.name)
            for agent in _dirs(self.root)
            if agent.name != self.work.name
            for repo in _dirs(agent)
        ]

    def accesses(self, agent_id: str, name: str) -> list[str]:
        """The ID of the access of each store."""
        found = (_STORE.fullmatch(d.name) for d in _dirs(self.folder(agent_id, name)))
        return [m[1] for m in found if m is not None]

    async def remove_repository(self, agent_id: str, name: str) -> None:
        await self.remove(self.folder(agent_id, name))
        with contextlib.suppress(OSError):
            await run_to_end((self.root / agent_id).rmdir)

    # ------------------------------------------------------------ reads

    async def base(
        self, repo: Path, commit: str, head: str, borrow: Path
    ) -> str | None:
        """The newest commit that both have, or ``None``."""
        try:
            out = await self._git.run(
                home_of(repo), repo, "merge-base", commit, head, borrow=borrow
            )
        except MirrorError as err:
            if err.code != "git_failed":
                raise
            return None
        return out.decode().split("\n", 1)[0].strip() or None

    async def title(self, repo: Path, commit: str, borrow: Path) -> str:
        """The first line of the commit message: data of the program."""
        out = await self._git.run(
            home_of(repo),
            repo,
            "log",
            "-1",
            "--no-decorate",
            "--encoding=UTF-8",
            f"--format=%<({_TITLE_CHARS},trunc)%s",
            "--end-of-options",
            commit,
            borrow=borrow,
        )
        return out.decode("utf-8", "replace").strip()

    # ------------------------------------------------------------ writes

    async def follow(
        self,
        main: Path,
        mirror: Path,
        head: str,
        rewritten: Callable[[], Awaitable[None]],
    ) -> None:
        """Bring ``main`` (a clean copy) to the commit ``head`` of the mirror.

        When ``head`` does not follow the old commit, the clean copy is made again
        from nothing, so it keeps no old commit. ``rewritten`` runs before the new
        copy takes its place: a stop of the app between the two repeats both."""
        old = None
        if await self.whole(main):
            await self.unlock(main)
            old = (await self.refs(main, MAIN)).get(MAIN)
            if old == head:
                return
        if old is not None:
            try:
                await self._copy(main, mirror)
            except MirrorError as err:
                if err.code != "git_failed":
                    raise
            if (await self.refs(main, MAIN)).get(MAIN) == head:
                return
        fresh = main.with_name(_NEW_DIR)
        await self.remove(fresh)
        await self.init(fresh)
        await self._copy(fresh, mirror)
        if (await self.refs(fresh, MAIN)).get(MAIN) != head:
            raise MirrorError("changed", "main of the mirror moved during the copy")
        if old is not None and not (
            await self.has(fresh, old) and await self.reached(fresh, old, head)
        ):
            await rewritten()
        await self.remove(main)
        await run_to_end(fresh.rename, main)

    async def _copy(self, repo: Path, mirror: Path) -> None:
        async with GIT_WRITES.write():
            await self._git.run(
                home_of(repo),
                repo,
                "fetch",
                "--quiet",
                "--no-tags",
                "--no-recurse-submodules",
                "--no-write-fetch-head",
                "--end-of-options",
                url_of(mirror),
                f"{MAIN}:{MAIN}",
                # The mirror checked each object.
                options=(
                    *_FETCH_OPTIONS,
                    "transfer.fsckObjects=false",
                    "fetch.fsckObjects=false",
                ),
                watch=True,
            )

    async def make_room(
        self, agent_id: str, store: Path, more: int, borrow: Path | None
    ) -> bool:
        """True when the store and the agent have room for ``more`` bytes. ``borrow``
        as in ``receive``: a store that borrows nothing keeps all its objects."""
        if await asyncio.to_thread(_size, store) + more > self.limits.store_bytes:
            # The old commits of the branches are of no use.
            async with GIT_WRITES.write():
                with self._timed(store):
                    for step in (
                        ("repack", "-a", "-d", "-l", "-q"),
                        ("prune", "--expire=now"),
                    ):
                        await self._push_git.run(
                            home_of(store), store, *step, borrow=borrow
                        )
            if await asyncio.to_thread(_size, store) + more > self.limits.store_bytes:
                return False
        total = await asyncio.to_thread(self._agent_size, agent_id)
        return total + more <= self.limits.agent_bytes

    def _agent_size(self, agent_id: str) -> int:
        return sum(
            _size(folder)
            for repo in _dirs(self.root / agent_id)
            for folder in _dirs(repo)
            if _STORE.fullmatch(folder.name)
        )

    # ------------------------------------------------------------ outputs

    async def bundle(
        self, store: Path, proposal_id: str, head: str, borrow: Path, path: Path
    ) -> None:
        """Write a git bundle with the commits that ``head`` does not have."""
        await self._git.run(
            home_of(store),
            store,
            "bundle",
            "create",
            "--quiet",
            str(path),
            f"{KEPT}{proposal_id}",
            f"^{head}",
            borrow=borrow,
        )


def _dirs(path: Path) -> list[Path]:
    if not path.is_dir():
        return []
    return sorted(d for d in path.iterdir() if d.is_dir() and not d.is_symlink())
