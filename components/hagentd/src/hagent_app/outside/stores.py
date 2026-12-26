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
import os
import re
import shutil
import time
import uuid
from collections import defaultdict
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Final

from hagent_app.backup.gate import GIT_WRITES
from hagent_app.common.threads import run_to_end
from hagent_app.machine.mirror import (
    _FETCH_OPTIONS,
    MAIN,
    MIB,
    MirrorError,
    MirrorGit,
    MirrorLimits,
    _size,
)
from hagent_app.outside.push import HEADS, ZERO
from hagent_app.skills.fetch import FetchError, _end, _kill, _read_errors

KEPT: Final = "refs/proposals/"
_MAIN_DIR: Final = "main.git"
_NEW_DIR: Final = "main.new.git"
_STORE = re.compile(r"([0-9a-f]{32})\.git")
_CHUNK: Final = 64 * 1024
_REFS_BYTES: Final = 1 * MIB
_TITLE_CHARS: Final = 300
# A push can make git compute for long. The other work of the host goes first.
_NICE: Final = ("nice", "-n", "10")

_RECEIVE = (
    "receive.fsckObjects=true",
    # Keep the pack: no push makes thousands of files.
    "receive.unpackLimit=1",
    "receive.autogc=false",
    "receive.denyDeletes=true",
    "receive.advertisePushOptions=false",
    "receive.shallowUpdate=false",
    f"receive.hideRefs={KEPT.rstrip('/')}",
)
_UPLOAD = (
    "uploadpack.allowFilter=false",
    "uploadpack.allowRefInWant=false",
    "uploadpack.advertiseBundleURIs=false",
)


@dataclass(frozen=True, slots=True)
class StoreLimits:
    """The runaway limits of the proposals."""

    # One push: its bytes on the wire and its objects.
    body_bytes: int = 256 * MIB
    # All bodies in upload together, also of many accesses.
    bodies_bytes: int = 1024 * MIB
    # The part of one access, so one alone stops no other.
    access_bodies_bytes: int = 256 * MIB
    objects: int = 200_000
    # git for one push, and for all pushes of one access in an hour. A pack of some KB
    # can make git compute until its time ends.
    push_seconds: float = 60.0
    push_hour_seconds: float = 300.0
    # The body of a fetch: the commits that the client has.
    fetch_body_bytes: int = 8 * MIB
    fetch_seconds: float = 900.0
    # One store, and all stores of one agent.
    store_bytes: int = 512 * MIB
    agent_bytes: int = 4096 * MIB
    open_of_access: int = 20
    open_of_agent: int = 100
    git: MirrorLimits = field(default_factory=MirrorLimits)


class StoreGit(MirrorGit):
    """``MirrorGit`` with an input file, borrowed objects and an output stream, at a
    low priority."""

    async def spawn(
        self,
        command: list[str],
        env: dict[str, str],
        *,
        stdout: Any = asyncio.subprocess.PIPE,
        stdin: Any = asyncio.subprocess.DEVNULL,
    ) -> asyncio.subprocess.Process:
        return await super().spawn([*_NICE, *command], env, stdout=stdout, stdin=stdin)

    async def run(  # noqa: PLR0913 - keyword-only options of one step
        self,
        home: Path,
        repo: Path,
        *args: str,
        borrow: Path | None = None,
        options: tuple[str, ...] = (),
        stdin: IO[bytes] | None = None,
        watch: bool = False,
        max_output: int = _CHUNK,
    ) -> bytes:
        """The output of ``git <args>`` on ``repo``. Raise ``MirrorError``."""
        command, env = self._step(home, repo, args, options)
        if borrow is not None:
            env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = str(borrow / "objects")
        try:
            return await self._run_bytes(
                command,
                env,
                repo=repo if watch else None,
                watch=watch,
                max_output=max_output,
                stdin=asyncio.subprocess.DEVNULL if stdin is None else stdin,
            )
        except FetchError as err:
            raise MirrorError(err.code, err.message) from None

    async def stream(
        self, home: Path, repo: Path, *args: str, stdin: IO[bytes] | None = None
    ) -> AsyncGenerator[bytes]:
        """The output of ``git upload-pack`` as it comes. Each end of the
        generator, also an early one, kills git. The caller sets the time limit."""
        command, env = self._step(home, repo, ("upload-pack", *args), _UPLOAD)
        # The app sets the version. The header of the client never goes into the
        # environment.
        env["GIT_PROTOCOL"] = "version=2"
        process = await self.spawn(
            [*command, str(repo)],
            env,
            stdin=asyncio.subprocess.DEVNULL if stdin is None else stdin,
        )
        assert process.stdout is not None  # noqa: S101 - a pipe
        assert process.stderr is not None  # noqa: S101 - a pipe
        errors = asyncio.create_task(_read_errors(process.stderr))
        try:
            while chunk := await process.stdout.read(_CHUNK):
                yield chunk
            if await process.wait() != 0:
                raise MirrorError("git_failed", "git upload-pack failed")
        finally:
            if process.returncode is None:
                _kill(process)
                await asyncio.shield(_end(process))
            errors.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await errors


class Stores:
    """The clean copies and the stores under ``root``: one folder for each agent
    and repository. The caller holds the lock of the repository for each step that
    writes."""

    def __init__(self, root: Path, limits: StoreLimits | None = None) -> None:
        # git reads these paths in URLs and from other folders.
        self.root = root.absolute()
        self.limits = limits or StoreLimits()
        self._git = StoreGit(self.limits.git)
        self._push_git = StoreGit(
            MirrorLimits(
                git_seconds=self.limits.push_seconds,
                total_bytes=self.limits.store_bytes,
                git_memory=self.limits.git.git_memory,
            )
        )
        self._seconds: defaultdict[Path, float] = defaultdict(float)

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

    async def remove(self, path: Path) -> None:
        """Move the folder away, then delete it. So a stop of the app leaves no half of
        a repository: ``prepare`` deletes the rest."""
        await run_to_end(_remove, path, self.work / f"{uuid.uuid4().hex}.old")

    async def whole(self, repo: Path) -> bool:
        """True when the folder is a repository with all its parts."""
        return await asyncio.to_thread(_whole, repo)

    async def unlock(self, repo: Path) -> None:
        """Remove what a killed git left. The caller holds the lock of the
        repository."""
        await run_to_end(_clean, repo)

    async def remove_repository(self, agent_id: str, name: str) -> None:
        await self.remove(self.folder(agent_id, name))
        with contextlib.suppress(OSError):
            await run_to_end((self.root / agent_id).rmdir)

    # ------------------------------------------------------------ reads

    async def refs(self, repo: Path, prefix: str) -> dict[str, str]:
        out = await self._git.run(
            _home(repo),
            repo,
            "for-each-ref",
            "--format=%(objectname) %(refname)",
            prefix,
            max_output=_REFS_BYTES,
        )
        lines = [line.split(" ", 1) for line in out.decode().splitlines()]
        return {ref: ident for ident, ref in lines}

    async def has(self, repo: Path, commit: str) -> bool:
        """True when ``repo`` itself holds the commit."""
        try:
            await self._git.run(
                _home(repo), repo, "cat-file", "-e", f"{commit}^{{commit}}"
            )
        except MirrorError as err:
            if err.code != "git_failed":
                raise
            return False
        return True

    async def reached(
        self, repo: Path, commit: str, head: str, borrow: Path | None = None
    ) -> bool:
        """True when ``head`` reaches ``commit``. Both must exist."""
        out = await self._git.run(
            _home(repo),
            repo,
            "rev-list",
            "--max-count=1",
            "--end-of-options",
            commit,
            f"^{head}",
            borrow=borrow,
        )
        return not out.strip()

    async def base(
        self, repo: Path, commit: str, head: str, borrow: Path
    ) -> str | None:
        """The newest commit that both have, or ``None``."""
        try:
            out = await self._git.run(
                _home(repo), repo, "merge-base", commit, head, borrow=borrow
            )
        except MirrorError as err:
            if err.code != "git_failed":
                raise
            return None
        return out.decode().split("\n", 1)[0].strip() or None

    async def title(self, repo: Path, commit: str, borrow: Path) -> str:
        """The first line of the commit message: data of the program."""
        out = await self._git.run(
            _home(repo),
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

    async def init(self, repo: Path) -> None:
        if await self.whole(repo):
            return
        await self.remove(repo)
        await asyncio.to_thread(_home(repo).mkdir, parents=True, exist_ok=True)
        await self._git.run(
            _home(repo),
            repo,
            "init",
            "--quiet",
            "--bare",
            "--template=",
            "--initial-branch=main",
        )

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
                _home(repo),
                repo,
                "fetch",
                "--quiet",
                "--no-tags",
                "--no-recurse-submodules",
                "--no-write-fetch-head",
                "--end-of-options",
                _url(mirror),
                f"{MAIN}:{MAIN}",
                # The mirror checked each object.
                options=(
                    *_FETCH_OPTIONS,
                    "transfer.fsckObjects=false",
                    "fetch.fsckObjects=false",
                ),
                watch=True,
            )

    async def set_ref(self, repo: Path, ref: str, commit: str | None) -> None:
        """Move or delete one ref."""
        args = ("-d", ref) if commit is None else (ref, commit)
        async with GIT_WRITES.write():
            await self._git.run(_home(repo), repo, "update-ref", "--no-deref", *args)

    # ------------------------------------------------------------ a push

    @contextmanager
    def _timed(self, store: Path) -> Iterator[None]:
        """Count the time of git for the pushes to a store, also when git fails."""
        start = time.monotonic()
        try:
            yield
        finally:
            self._seconds[store] += time.monotonic() - start

    def take_seconds(self, store: Path) -> float:
        """The time since the last call."""
        return self._seconds.pop(store, 0.0)

    async def complete(self, store: Path) -> bool:
        """True when the store holds each object that its refs reach. A store that
        borrowed objects of ``main`` does not."""
        try:
            with self._timed(store):
                await self._push_git.run(
                    _home(store), store, "rev-list", "--objects", "--quiet", "--all"
                )
        except MirrorError as err:
            if err.code != "git_failed":
                raise
            return False
        return True

    async def advertise(self, store: Path, borrow: Path | None) -> bytes:
        """The refs of a store for ``git push``. With ``borrow``, the commit of the
        clean copy too, so that git sends only the new objects."""
        return await self._git.run(
            _home(store),
            store,
            "receive-pack",
            "--stateless-rpc",
            "--http-backend-info-refs",
            str(store),
            borrow=borrow,
            options=_RECEIVE,
            max_output=_REFS_BYTES,
        )

    async def receive(self, store: Path, body: IO[bytes], borrow: Path | None) -> None:
        """Give a checked push to git. git keeps the new objects apart until it
        checked them. Raise ``MirrorError``. No error is no success: the caller reads
        the ref."""
        await self.unlock(store)
        try:
            # A pause of the writes does not count as time of the program.
            async with GIT_WRITES.write():
                with self._timed(store):
                    await self._push_git.run(
                        _home(store),
                        store,
                        "receive-pack",
                        "--stateless-rpc",
                        str(store),
                        borrow=borrow,
                        options=(
                            *_RECEIVE,
                            f"receive.maxInputSize={self.limits.body_bytes}",
                        ),
                        stdin=body,
                        watch=True,
                    )
        finally:
            await self.unlock(store)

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
                            _home(store), store, *step, borrow=borrow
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

    def upload(
        self, main: Path, *args: str, stdin: IO[bytes] | None = None
    ) -> AsyncGenerator[bytes]:
        """``git upload-pack`` on a clean copy."""
        return self._git.stream(
            _home(main), main, "--strict", "--stateless-rpc", *args, stdin=stdin
        )

    async def bundle(
        self, store: Path, proposal_id: str, head: str, borrow: Path, path: Path
    ) -> None:
        """Write a git bundle with the commits that ``head`` does not have."""
        await self._git.run(
            _home(store),
            store,
            "bundle",
            "create",
            "--quiet",
            str(path),
            f"{KEPT}{proposal_id}",
            f"^{head}",
            borrow=borrow,
        )


def _whole(repo: Path) -> bool:
    return (
        (repo / "HEAD").is_file()
        and (repo / "config").is_file()
        and (repo / "objects").is_dir()
        and (repo / "refs").is_dir()
    )


def _remove(path: Path, trash: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        path.rename(trash)
        shutil.rmtree(trash, ignore_errors=True)


def _url(repo: Path) -> str:
    """git takes only an absolute path in a URL."""
    return f"file://{repo.absolute()}"


def _home(repo: Path) -> Path:
    return repo.with_name("home")


def _dirs(path: Path) -> list[Path]:
    if not path.is_dir():
        return []
    return sorted(d for d in path.iterdir() if d.is_dir() and not d.is_symlink())


def _clean(store: Path) -> None:
    """Remove what a killed git left: its locks and the objects that it did not
    accept. The caller holds the lock of the repository, so no git writes now."""
    objects = store / "objects"
    for root, folders, files in os.walk(store):
        # A branch can have a name such as "tmp_x".
        ours = Path(root).is_relative_to(objects)
        for name in [n for n in folders if ours and n.startswith("tmp_objdir-")]:
            shutil.rmtree(Path(root, name), ignore_errors=True)
            folders.remove(name)
        for name in files:
            if name.endswith(".lock") or (ours and name.startswith("tmp_")):
                with contextlib.suppress(OSError):
                    Path(root, name).unlink()


def conflict(branch: str, refs: dict[str, str]) -> str | None:
    """Another branch that cannot exist beside ``branch``: git keeps ``a`` and
    ``a/b`` not at the same time."""
    for ref in refs:
        other = ref.removeprefix(HEADS)
        if other != branch and (
            other.startswith(f"{branch}/") or branch.startswith(f"{other}/")
        ):
            return other
    return None


def current(refs: dict[str, str], ref: str) -> str:
    return refs.get(ref, ZERO)
