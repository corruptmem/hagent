"""The git steps of the repositories that the app serves (design-machine sections 21.10
and 21.11). ``serve.py`` holds the HTTP part, and ``wire.py`` the text of a push.

Rules:

- With protocol v2, ``git upload-pack`` gives each object of a repository whose ID
  the client knows, also one that no ref reaches. The caller chooses a repository
  that holds nothing else.
- No repository has an ``alternates`` file, and no git step borrows the objects of
  another repository.
- Each git process runs with the settings and the limits of ``MirrorGit``: no hooks,
  no inherited configuration, ``fsck`` on, a memory limit, a time limit and a kill of
  its process group.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import tempfile
import time
import uuid
from collections import defaultdict
from collections.abc import AsyncGenerator, Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Final

from hagent_app.backup.gate import GIT_WRITES, Guard
from hagent_app.common.threads import run_to_end
from hagent_app.machine.mirror import (
    LIST_CHANGES,
    MIB,
    MirrorError,
    MirrorGit,
    MirrorLimits,
    changes,
)
from hagent_app.repos.wire import HEADS, ZERO
from hagent_app.skills.fetch import FetchError, _end, _kill, _read_errors

_CHUNK: Final = 64 * 1024
_REFS_BYTES: Final = 1 * MIB
# How often a push looks if its client is still there.
GONE_SECONDS: Final = 0.5
# The options of a fetch from another repository of the app: it checked each object.
LOCAL: Final = (
    "protocol.file.allow=always",
    "transfer.fsckObjects=false",
    "fetch.fsckObjects=false",
)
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
)
_UPLOAD = (
    "uploadpack.allowFilter=false",
    "uploadpack.allowRefInWant=false",
    "uploadpack.advertiseBundleURIs=false",
)


@dataclass(frozen=True, slots=True)
class ServeLimits:
    """The runaway limits of one kind of git server."""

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
    git: MirrorLimits = field(default_factory=MirrorLimits)


class StoreGit(MirrorGit):
    """``MirrorGit`` with an input file and an output stream, at a low priority."""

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
        options: tuple[str, ...] = (),
        stdin: IO[bytes] | None = None,
        watch: bool = False,
        max_output: int = _CHUNK,
        env: Mapping[str, str] | None = None,
    ) -> bytes:
        """The output of ``git <args>`` on ``repo``. ``env`` adds variables, for
        example the credential of a remote. Raise ``MirrorError``."""
        command, found = self._step(home, repo, args, options)
        env = found | dict(env or {})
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
        self,
        home: Path,
        repo: Path,
        *args: str,
        stdin: IO[bytes] | None = None,
        options: tuple[str, ...] = (),
    ) -> AsyncGenerator[bytes]:
        """The output of ``git upload-pack`` as it comes. Each end of the
        generator, also an early one, kills git. The caller sets the time limit."""
        command, env = self._step(
            home, repo, ("upload-pack", *args), (*_UPLOAD, *options)
        )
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


class GitStore:
    """The git steps on bare repositories. ``work`` is a folder for the removed ones.
    git shows no ref below ``hidden``. The caller holds the lock of the repository for
    each step that writes. With ``into_hidden``, a push can write a hidden ref: the
    caller wrote the command list itself. A step that changes a ref runs inside its
    ``guard``."""

    def __init__(
        self,
        limits: ServeLimits,
        work: Path,
        hidden: tuple[str, ...] = (),
        *,
        into_hidden: bool = False,
    ) -> None:
        self._into_hidden = into_hidden
        self._work = work
        self._hidden = tuple(f"transfer.hideRefs={h.rstrip('/')}" for h in hidden)
        self._git = StoreGit(limits.git)
        self._push_git = StoreGit(
            MirrorLimits(
                git_seconds=limits.push_seconds,
                total_bytes=limits.store_bytes,
                git_memory=limits.git.git_memory,
            )
        )
        self.limits = limits
        self._seconds: defaultdict[Path, float] = defaultdict(float)

    # ------------------------------------------------------------ folders

    async def remove(self, path: Path) -> None:
        """Move the folder away, then delete it. So a stop of the app leaves no half of
        a repository: ``prepare`` deletes the rest."""
        await run_to_end(_remove, path, self._work / f"{uuid.uuid4().hex}.old")

    async def whole(self, repo: Path) -> bool:
        """True when the folder is a repository with all its parts."""
        return await asyncio.to_thread(_whole, repo)

    async def unlock(self, repo: Path) -> None:
        """Remove what a killed git left. The caller holds the lock of the
        repository."""
        await run_to_end(_clean, repo)

    # ------------------------------------------------------------ reads

    async def refs(self, repo: Path, prefix: str) -> dict[str, str]:
        out = await self._git.run(
            home_of(repo),
            repo,
            "for-each-ref",
            "--format=%(objectname) %(refname)",
            prefix,
            max_output=_REFS_BYTES,
        )
        # Only ``\n`` ends a line: the name of a branch can hold other separators.
        text = out.decode("utf-8", "surrogateescape")
        lines = [line.split(" ", 1) for line in text.split("\n") if line]
        return {ref: ident for ident, ref in lines}

    async def has(self, repo: Path, commit: str) -> bool:
        """True when ``repo`` itself holds the commit."""
        try:
            await self._git.run(
                home_of(repo), repo, "cat-file", "-e", f"{commit}^{{commit}}"
            )
        except MirrorError as err:
            if err.code != "git_failed":
                raise
            return False
        return True

    async def is_commit(self, repo: Path, ident: str) -> bool:
        out = await self._git.run(home_of(repo), repo, "cat-file", "-t", ident)
        return out.strip() == b"commit"

    async def reached(self, repo: Path, commit: str, head: str) -> bool:
        """True when ``head`` reaches ``commit``. Both must exist."""
        out = await self._git.run(
            home_of(repo),
            repo,
            "rev-list",
            "--max-count=1",
            "--end-of-options",
            commit,
            f"^{head}",
        )
        return not out.strip()

    async def count(self, repo: Path, commit: str, known: str | None) -> int:
        """The commits that ``commit`` has and ``known`` does not have."""
        out = await self._git.run(
            home_of(repo),
            repo,
            "rev-list",
            "--count",
            "--end-of-options",
            commit,
            *(() if known is None else (f"^{known}",)),
        )
        return int(out)

    async def log(
        self, repo: Path, commit: str, known: str | None, limit: int
    ) -> list[tuple[str, str, str]]:
        """The ID, the author and the title of the newest ``limit`` commits that
        ``known`` does not have. The author and the title are data of the writer. They
        are empty when they are too long for the app."""
        fields = "%H%x00%<(100,trunc)%an%x00%<(300,trunc)%s"
        for form in (fields, "%H%x00%x00"):
            try:
                out = await self._git.run(
                    home_of(repo),
                    repo,
                    "log",
                    f"--max-count={limit}",
                    "--no-decorate",
                    "--encoding=UTF-8",
                    f"--format={form}",
                    "--end-of-options",
                    commit,
                    *(() if known is None else (f"^{known}",)),
                )
            except MirrorError:
                if form != fields:
                    raise
            else:
                break
        found = []
        for line in out.decode("utf-8", "replace").split("\n"):
            if line:
                ident, author, title = line.split("\0", 2)
                found.append((ident, author, title))
        return found

    # ------------------------------------------------------------ writes

    async def init(self, repo: Path) -> None:
        if await self.whole(repo):
            return
        await self.remove(repo)
        await asyncio.to_thread(home_of(repo).mkdir, parents=True, exist_ok=True)
        await self._git.run(
            home_of(repo),
            repo,
            "init",
            "--quiet",
            "--bare",
            "--template=",
            "--initial-branch=main",
        )

    async def move(
        self,
        repo: Path,
        moves: Sequence[tuple[str, str, str]],
        guard: Guard = GIT_WRITES.write,
    ) -> None:
        """Move refs, each from its old to its new commit (``ZERO``: no ref). git
        makes all deletes or none, and then all other moves or none. The deletes go
        first: a new branch ``a/b`` needs the place of an old branch ``a``."""
        gone = [f"delete {ref} {old}\n" for ref, old, new in moves if new == ZERO]
        other = [
            f"update {ref} {new} {old}\n" for ref, old, new in moves if new != ZERO
        ]
        async with guard():
            # A cancel waits for the end, so it leaves no half of the moves.
            task = asyncio.ensure_future(self._move(repo, (gone, other)))
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                while not task.done():
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.wait([task])
                if not task.cancelled():
                    task.exception()  # Read it, else asyncio logs it.
                raise

    async def _move(self, repo: Path, steps: tuple[list[str], ...]) -> None:
        for lines in filter(None, steps):
            with tempfile.TemporaryFile(buffering=0) as text:
                text.write("".join(lines).encode("utf-8", "surrogateescape"))
                text.seek(0)
                await self._git.run(
                    home_of(repo),
                    repo,
                    "update-ref",
                    "--no-deref",
                    "--stdin",
                    stdin=text,
                )

    async def fetch(
        self,
        git: StoreGit,
        repo: Path,
        url: str,
        *refspecs: str,
        env: Mapping[str, str] | None = None,
        options: tuple[str, ...] = (),
    ) -> list[tuple[str, str, str]]:
        """Copy the commits of ``refspecs`` from a remote on another host, or from
        another repository of the app (``LOCAL``). No ref changes: return the moves for
        ``move``, also the deletes of the refs that the remote lost. ``git`` has the
        limits. A redirect ends the fetch: it could take the credential to another
        host."""
        async with GIT_WRITES.write():
            out = await git.run(
                home_of(repo),
                repo,
                "fetch",
                *LIST_CHANGES,
                "--prune",
                "--no-tags",
                "--no-recurse-submodules",
                "--end-of-options",
                url,
                *refspecs,
                options=(
                    *options,
                    "http.followRedirects=false",
                    "http.lowSpeedLimit=1000",
                    "http.lowSpeedTime=20",
                    "transfer.bundleURI=false",
                ),
                watch=True,
                max_output=_REFS_BYTES,
                env=env,
            )
        return changes(out.decode("utf-8", "surrogateescape"))

    async def pack(self, repo: Path) -> None:
        """Make one pack of what the refs reach, and drop the rest."""
        for step in (("repack", "-a", "-d", "-l", "-q"), ("prune", "--expire=now")):
            async with GIT_WRITES.write():
                await self._push_git.run(home_of(repo), repo, *step)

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

    def _hiding(self, only: tuple[str, ...] | None) -> tuple[str, ...]:
        """The options that hide refs. ``only``: git shows no ref but the ones that
        start with one of these."""
        if only is None:
            return self._hidden
        return tuple(
            f"transfer.hideRefs={r}" for r in ("refs", *(f"!{o}" for o in only))
        )

    async def advertise(
        self, store: Path, only: tuple[str, ...] | None = None
    ) -> bytes:
        """The refs of a store for ``git push``. ``only`` as in ``_hiding``."""
        return await self._git.run(
            home_of(store),
            store,
            "receive-pack",
            "--stateless-rpc",
            "--http-backend-info-refs",
            str(store),
            options=(*_RECEIVE, *self._hiding(only)),
            max_output=_REFS_BYTES,
        )

    async def receive(
        self,
        store: Path,
        body: IO[bytes],
        guard: Guard = GIT_WRITES.write,
    ) -> None:
        """Give a checked push to git. git keeps the new objects apart until it
        checked them. Raise ``MirrorError``. No error is no success: the caller reads
        the ref."""
        await self.unlock(store)
        try:
            # A pause of the writes does not count as time of the program.
            async with guard():
                with self._timed(store):
                    await self._push_git.run(
                        home_of(store),
                        store,
                        "receive-pack",
                        "--stateless-rpc",
                        str(store),
                        options=(
                            *_RECEIVE,
                            *(() if self._into_hidden else self._hidden),
                            f"receive.maxInputSize={self.limits.body_bytes}",
                        ),
                        stdin=body,
                        watch=True,
                    )
        finally:
            await self.unlock(store)

    async def receive_until(
        self,
        store: Path,
        body: IO[bytes],
        stop: Callable[[], bool],
        guard: Guard = GIT_WRITES.write,
    ) -> str | None:
        """``receive``, and end git when ``stop`` says so. Return the code of the
        fault. After each end, the ref says if the push worked."""
        task = asyncio.create_task(self.receive(store, body, guard))
        try:
            while not (await asyncio.wait([task], timeout=GONE_SECONDS))[0]:
                if stop():
                    return "gone"
            await task
        except MirrorError as err:
            return err.code
        finally:
            if not task.done():
                task.cancel()
                await asyncio.wait([task])
                if not task.cancelled():
                    # Read the fault, else asyncio logs it.
                    task.exception()
        return None

    # ------------------------------------------------------------ a fetch

    def upload(
        self,
        repo: Path,
        *args: str,
        stdin: IO[bytes] | None = None,
        only: tuple[str, ...] | None = None,
    ) -> AsyncGenerator[bytes]:
        """``git upload-pack``. ``only`` as in ``_hiding``."""
        return self._git.stream(
            home_of(repo),
            repo,
            "--strict",
            "--stateless-rpc",
            *args,
            stdin=stdin,
            options=self._hiding(only),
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


def url_of(repo: Path) -> str:
    """git takes only an absolute path in a URL."""
    return f"file://{repo.absolute()}"


def home_of(repo: Path) -> Path:
    return repo.with_name("home")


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
