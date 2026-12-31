"""A stand-in for the git programs that the app starts (TASK-299.1).

It has the refs of the stores and of the remotes in memory, and the rules of git for a
change of a ref: the old commit must be right, a push must be a fast-forward or have a
lease. It has no files and no objects: a commit is only a name with a parent. So a test
of the order of the steps in the app needs no process. ``git_host.py`` is for the tests
of git itself.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

HEADS = "refs/heads/"
ZERO = "0" * 40
# Above the largest process ID of Linux, so a kill of its group finds nothing.
_NO_PROCESS = 2**30

type _Result = tuple[int, bytes, bytes]


@dataclass
class _Store:
    refs: dict[str, str] = field(default_factory=dict)
    commits: set[str] = field(default_factory=set)


class _Process:
    """One command. It works after its start and ends later, as a process does. A kill
    before its work leaves everything as it is."""

    pid = _NO_PROCESS

    def __init__(self, work: Coroutine[Any, Any, _Result]) -> None:
        self.stdout, self.stderr = asyncio.StreamReader(), asyncio.StreamReader()
        self.returncode: int | None = None
        self._ended = asyncio.Event()
        self._task = asyncio.create_task(self._run(work))

    async def _run(self, work: Coroutine[Any, Any, _Result]) -> None:
        result: _Result = (-9, b"", b"")
        try:
            result = await work
        finally:
            self.returncode, out, err = result
            self.stdout.feed_data(out)
            self.stderr.feed_data(err)
            self.stdout.feed_eof()
            self.stderr.feed_eof()
            self._ended.set()

    def kill(self) -> None:
        self._task.cancel()

    async def wait(self) -> int:
        await self._ended.wait()
        assert self.returncode is not None
        return self.returncode

    async def communicate(self) -> tuple[bytes, bytes]:
        out, err = await self.stdout.read(), await self.stderr.read()
        await self.wait()
        return out, err


class FakeGit:
    def __init__(self) -> None:
        self.parents: dict[str, str | None] = {}
        self.stores: dict[Path, _Store] = {}
        # The refs of each remote, by its address, and the public ones.
        self.remotes: dict[str, dict[str, str]] = {}
        self.public: set[str] = set()
        # The branches that the remote refuses.
        self.refuse: set[str] = set()
        # The names of the commands that ran.
        self.started: list[str] = []
        # By command. ``before``: the connection ends before the remote gets it.
        # ``after``: the remote did it, and its answer does not arrive.
        self.faults: dict[str, str] = {}
        # A step before or after the next run of a command.
        self.before: dict[str, Callable[[], Awaitable[None]]] = {}
        self.after: dict[str, Callable[[], Awaitable[None]]] = {}

    def commit(self, name: str, parent: str | None = None) -> str:
        ident = hashlib.sha1(name.encode(), usedforsecurity=False).hexdigest()
        self.parents[ident] = parent
        return ident

    def save(self) -> Any:
        return copy.deepcopy((self.stores, self.remotes))

    def load(self, saved: Any) -> None:
        self.stores, self.remotes = copy.deepcopy(saved)

    def _reaches(self, head: str, commit: str) -> bool:
        at: str | None = head
        while at is not None and at != commit:
            at = self.parents[at]
        return at is not None

    # ------------------------------------------------------------ the commands

    async def spawn(self, *command: Any, stdin: Any = None, **_: Any) -> _Process:
        """In place of ``asyncio.create_subprocess_exec``."""
        words = [str(word) for word in command]
        words = words[words.index("git") + 1 :]
        store = Path()
        while words[0].startswith("-"):
            if words[0].startswith("--git-dir="):
                store = Path(words[0].removeprefix("--git-dir="))
            del words[: 2 if words[0] in {"-c", "-C"} else 1]
        name, *args = words
        # A command that the stand-in does not know fails the test here.
        step: Callable[..., _Result] = getattr(self, "_" + name.replace("-", "_"))
        data = b"" if stdin is None or isinstance(stdin, int) else stdin.read()
        await asyncio.sleep(0)
        self.started.append(name)
        return _Process(self._work(name, partial(step, store, args, data)))

    async def _work(self, name: str, step: Callable[[], _Result]) -> _Result:
        if hook := self.before.pop(name, None):
            await hook()
        fault = self.faults.get(name)
        result = (0, b"", b"") if fault == "before" else step()
        await asyncio.sleep(0)
        if hook := self.after.pop(name, None):
            await hook()
        return result if fault is None else (128, b"", b"fatal: Could not resolve host")

    def _init(self, store: Path, _args: list[str], _data: bytes) -> _Result:
        for folder in ("objects/pack", "refs"):
            (store / folder).mkdir(parents=True)
        for file in ("HEAD", "config"):
            (store / file).touch()
        self.stores[store] = _Store()
        return 0, b"", b""

    def _for_each_ref(self, store: Path, args: list[str], _data: bytes) -> _Result:
        form, prefix = args
        assert form == "--format=%(objectname) %(refname)"
        found = sorted(self.stores[store].refs.items())
        lines = [
            f"{commit} {ref}\n"
            for ref, commit in found
            if ref == prefix or ref.startswith(prefix.rstrip("/") + "/")
        ]
        return 0, "".join(lines).encode(), b""

    def _cat_file(self, store: Path, args: list[str], _data: bytes) -> _Result:
        known = args[1].removesuffix("^{commit}") in self.stores[store].commits
        return (0, b"commit\n", b"") if known else (128, b"", b"fatal: no object")

    def _rev_list(self, store: Path, args: list[str], _data: bytes) -> _Result:
        assert args[:2] == ["--max-count=1", "--end-of-options"]
        commit, head = args[2], args[3].removeprefix("^")
        if not {commit, head} <= self.stores[store].commits:
            return 128, b"", b"fatal: bad object"
        return 0, b"" if self._reaches(head, commit) else f"{commit}\n".encode(), b""

    def _update_ref(self, store: Path, args: list[str], data: bytes) -> _Result:
        assert args == ["--no-deref", "--stdin"]
        at = self.stores[store]
        refs = dict(at.refs)
        for line in data.decode().splitlines():
            kind, ref, *more = line.split(" ")
            old = more[-1]
            new = more[0] if kind == "update" else ZERO
            if refs.get(ref, ZERO) != old or (new != ZERO and new not in at.commits):
                return 128, b"", b"fatal: cannot lock ref"
            refs[ref] = new
            if new == ZERO:
                del refs[ref]
        # All moves or none.
        at.refs = refs
        return 0, b"", b""

    def _fetch(self, store: Path, args: list[str], _data: bytes) -> _Result:
        assert {"--dry-run", "--porcelain", "--prune"} <= set(args)
        url, spec = args[-2:]
        source, target = spec.removeprefix("+").replace("*", "").split(":")
        at, lines = self.stores[store], []
        theirs = {
            target + ref.removeprefix(source): commit
            for ref, commit in self.remotes[url].items()
        }
        for commit in theirs.values():
            self._copy(at, commit)
        for ref in sorted(theirs.keys() | at.refs.keys()):
            old, new = at.refs.get(ref, ZERO), theirs.get(ref, ZERO)
            if ref.startswith(target) and old != new:
                flag = "*" if old == ZERO else "-" if new == ZERO else "+"
                lines.append(f"{flag} {old} {new} {ref}\n")
        return 0, "".join(lines).encode(), b""

    def _copy(self, store: _Store, commit: str | None) -> None:
        while commit is not None:
            store.commits.add(commit)
            commit = self.parents[commit]

    def _repack(self, _store: Path, _args: list[str], _data: bytes) -> _Result:
        return 0, b"", b""

    _prune = _repack

    def _ls_remote(self, _store: Path, args: list[str], _data: bytes) -> _Result:
        # The app asks with no credential.
        if args[-1] in self.public:
            return 0, b"", b""
        return 128, b"", b"fatal: The requested URL returned error: 401"

    def _push(self, store: Path, args: list[str], _data: bytes) -> _Result:
        rest = args[args.index("--") + 1 :]
        leases = [a.partition("=")[2] for a in args if a.startswith("--force-with")]
        url, specs = rest[0], rest[1:]
        remote, bad = dict(self.remotes[url]), ""
        for spec in specs:
            new, ref = spec.split(":", 1)
            old = remote.get(ref)
            if ref.removeprefix(HEADS) in self.refuse:
                bad += f"!\t{spec}\t[remote rejected] (a rule)\n"
                continue
            if new and new not in self.stores[store].commits:
                return 128, b"", b"fatal: bad object"
            if leases:
                if f"{ref}:{old}" not in leases:
                    return 1, f"!\t{spec}\t[rejected] (stale info)\n".encode(), b""
            elif (
                "--force" not in args
                and old is not None
                and not (new and self._reaches(new, old))
            ):
                return 1, f"!\t{spec}\t[rejected] (fetch first)\n".encode(), b""
            remote[ref] = new
            if not new:
                del remote[ref]
        self.remotes[url] = remote
        return int(bool(bad)), bad.encode(), b""

    def _receive_pack(self, store: Path, args: list[str], data: bytes) -> _Result:
        at = self.stores[store]
        if "--http-backend-info-refs" in args:
            return self._for_each_ref(
                store, ["--format=%(objectname) %(refname)", HEADS], b""
            )
        command = data[4 : int(data[:4], 16)].partition(b"\0")[0]
        old, new, ref = command.decode().split(" ")
        if at.refs.get(ref, ZERO) == old:
            self._copy(at, new)
            at.refs[ref] = new
        return 0, b"", b""

    def _upload_pack(self, store: Path, _args: list[str], _data: bytes) -> _Result:
        return self._for_each_ref(
            store, ["--format=%(objectname) %(refname)", HEADS], b""
        )
