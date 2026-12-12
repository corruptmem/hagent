"""The agent repositories of code agents (design-code-first sections 5 and 7).

Terms:

- **Repository root**: ``<data folder>/agents``. It holds one folder for
  each code agent, and the empty git home folder ``.git-home``.
- **Approved content**: the bytes of a protected file that the app renders
  from the current agent definition and the approved environment files
  (``render.protected_files``, ``hagent_app.envs.store``).
- **Committed content**: the bytes of a protected file in the last commit
  of ``main``. The git directory belongs to the app, so the code of the
  agent cannot change it.
- **Sync**: one pass over the protected files. For each file it compares
  the tree, the committed content and the approved content:

  - The tree differs from the approved content and from the committed
    content: the agent (or something else) changed the file. The app
    writes the approved content back, and records the event
    ``protected_file_restored``.
  - The tree holds the committed content, and the approved content is
    new: the definition changed. The app writes the new content.
  - The approved content differs from the committed content: the app
    commits the file with the author ``operator``.
  - At the end, the index entry of each protected file must name the blob
    of ``main``. The app updates each entry that differs.

A tree that holds the approved content is never a change of the agent. So
a crash between the write and the commit records no false event.

**Written content** (TASK-66.2 review N2): before the sync writes a
protected file, it records the SHA-256 of the bytes in ``WRITTEN_FILE`` in
the git directory. The git directory belongs to the app, so the code of the
agent cannot change the record. A tree file that holds the written content
is no change of the agent either. Sequence: the sync writes v2, the app
crashes before the commit, the operator saves v3, the app starts. The tree
holds v2, the commit v1 and the approved content v3. Without the record,
the sync records ``protected_file_restored``. With it, the sync writes v3
and records nothing.

The app never reads a setting from the tree. The tree holds renderings
only. The database holds the definition.

**Repack** (TASK-66.20): ``RepoService.repack`` runs ``Git.repack`` under
the repository lock and records the result in ``REPACK_FILE`` in the git
directory: the time, the commit of ``main``, the size of the git directory
before and after, and the error of a failed repack. ``repack_due`` reads
that record. The **git size** is the sum of the sizes of the regular files
of the git directory and of the brain repository (``git_size``).

**Brain repository** (TASK-200, ``repos/brain_repo.py``): the app commits
the brain folder to the branch ``brain`` of a bare repository beside the
git directory (``commit_brain``), never to ``main``. Each commit of the
agent carries the brain folder (``brain_for_main``). The maintenance pass
repacks the brain repository and squashes it above its bound
(``maintain_brain``).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import logging
import os
import stat
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hagent_app.agents.service import AgentReader
from hagent_app.backup.gate import GIT_WRITES
from hagent_app.envs.files import EnvFiles
from hagent_app.envs.store import EnvStore
from hagent_app.harness.descriptor import Feature, has
from hagent_app.repos import accepted, brain, brain_repo, stale
from hagent_app.repos.git import (
    APP,
    EMPTY_TREE,
    OPERATOR,
    Git,
    GitError,
)
from hagent_app.repos.remote import PUSH_FILE, PushState, load_state
from hagent_app.repos.render import (
    AGENT_TOML,
    AGENTS_MD,
    GIT_EXCLUDES,
    LOCK,
    OLD_PATHS,
    PYPROJECT,
    SpliceError,
    core_block,
    core_of,
    layout_files,
    operator_section,
    protected_files,
    with_core,
    with_operator,
)
from hagent_app.repos.runtime_rewrite import add_runtime
from hagent_app.repos.tree import Refusal, prepare_root, read_file, write_file
from hagent_app.repos.trigger_rewrite import rewrite as rewrite_triggers

if TYPE_CHECKING:
    from hagent_app.agents.models import Agent
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

ROOT_DIR = "agents"
HOME_DIR = ".git-home"
TREE_DIR = "tree"
GIT_DIR = "git"
# The largest protected file that a sync reads. A larger file in the tree
# is refused, and the app writes the approved content back.
READ_LIMIT = 4 * 1024 * 1024
RESTORED = "protected_file_restored"
# The repository event of a rendered part (the core or the operator section)
# that the sync wrote back (TASK-109).
PART_RESTORED = "rendered_part_restored"
# The keys of the written record for the rendered parts.
CORE_PART = f"{AGENT_TOML}#core"
OPERATOR_PART = f"{AGENTS_MD}#operator"
# The repository event of a brain file that the brain commit skipped
# (TASK-66.18). ``main`` keeps the old bytes of that path.
BRAIN_SKIPPED = "brain_file_skipped"
# The record of the content that the sync last wrote for each protected
# file: path to SHA-256, JSON. It is in the git directory (app-owned).
WRITTEN_FILE = "hagent-written.json"
# The record of the last repack: JSON in the git directory (app-owned).
REPACK_FILE = "hagent-repack.json"
# A repository gets a repack after this many new commits of ``main``, and
# once a day at the quiet hour (``repack_due``).
REPACK_COMMITS = 100
REPACK_DAY = timedelta(hours=20)

# The outer UID of an agent (``SandboxUids.uid_for``), or None: the files
# then keep the UID of the app (tests and development).
type OwnerSource = Callable[[str], Awaitable[int | None]]


@dataclass(frozen=True, slots=True)
class RepoPaths:
    """The folders of one agent repository."""

    base: Path
    tree: Path
    git_dir: Path
    home: Path

    @property
    def brain_dir(self) -> Path:
        """The brain repository (``repos/brain_repo.py``, TASK-200)."""
        return self.base / brain_repo.BRAIN_GIT_DIR


@dataclass(frozen=True, slots=True)
class Restored:
    """A protected file that the sync wrote back. ``reason`` says why.

    ``also`` holds each other reason. A file with new bytes and a wrong
    mode gets the reason ``changed`` and ``also`` ``("mode",)``.
    """

    path: str
    reason: str
    also: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SyncReport:
    """The result of one sync.

    ``created`` is True when the sync made the repository. ``commit`` is the
    SHA of the new ``operator`` commit, or ``None``.
    """

    created: bool
    restored: tuple[Restored, ...]
    commit: str | None
    head: str | None


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _env_of(approved: dict[str, bytes]) -> EnvFiles:
    return EnvFiles(approved[PYPROJECT], approved[LOCK])


async def _brain_of_main(git: Git) -> tuple[set[str], dict[str, str]]:
    """The brain paths of the branch of ``git`` (``main``, or the brain
    branch), and the git object ID of each regular file among them (mode
    100644, the mode of each brain commit)."""
    out = await git.run(
        "ls-tree",
        "-r",
        "-z",
        "--full-tree",
        git.ref,
        "--",
        f":(literal){brain.BRAIN_DIR}",
    )
    tracked: set[str] = set()
    known: dict[str, str] = {}
    for item in out.split(b"\0"):
        meta, sep, raw = item.partition(b"\t")
        if not sep:
            continue
        path = raw.decode("utf-8", "surrogateescape")
        tracked.add(path)
        mode, _, rest = meta.partition(b" ")
        kind, _, sha = rest.partition(b" ")
        if mode == b"100644" and kind == b"blob" and sha:
            known[path] = sha.decode()
    return tracked, known


async def _brain_tree(git: Git) -> str:
    """The tree object of the brain folder in the branch of ``git``, or the
    empty tree."""
    return await git.object_id(f"{git.ref}:{brain.BRAIN_DIR}") or EMPTY_TREE


def _held_runs(out: bytes) -> dict[str, dict[str, int]]:
    """The runs of an ``ls-tree -r -z -l`` output of the history folder:
    for each run with its ``run.json``, the path and the size of each
    file."""
    prefix = f"{brain.HISTORY_DIR}/"
    held: dict[str, dict[str, int]] = {}
    named: set[str] = set()
    for item in out.split(b"\0"):
        # <mode> <type> <object> <size, padded>\t<path>
        meta, sep, raw = item.partition(b"\t")
        if not sep:
            continue
        name = raw.decode("utf-8", "surrogateescape")
        rest = name.removeprefix(prefix)
        if rest == name or "/" not in rest:
            continue
        run, sub = rest.split("/", 1)
        # A tree or a submodule has the size "-": it never matches.
        size_field = meta.rsplit(b" ", 1)[-1].strip()
        size = int(size_field) if size_field.isdigit() else -2
        held.setdefault(run, {})[name] = size
        if sub == "run.json":
            named.add(run)
    return {run: files for run, files in held.items() if run in named}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _same(data: bytes, _old: bytes | None) -> bytes:
    """The accepted bytes after an app write of ``data``."""
    return data


def _rendered(
    render: Callable[[bytes], bytes], fallback: bytes, old: bytes | None
) -> bytes:
    """The accepted bytes with the rendered part: ``render`` of the old
    accepted bytes, or ``fallback`` (the new committed bytes) when there
    are none or the part does not fit in them."""
    if old is None:
        return fallback
    try:
        return render(old)
    except SpliceError:
        return fallback


def _part_sha(part: object) -> str:
    """The hash of a rendered part: the text of the operator section, or
    the data of the core."""
    if isinstance(part, str):
        return _sha256(part.encode())
    return _sha256(json.dumps(part, sort_keys=True).encode())


def read_written(git_dir: Path) -> dict[str, str]:
    """The SHA-256 of the content that the sync last wrote for each path."""
    try:
        data = json.loads((git_dir / WRITTEN_FILE).read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items() if isinstance(v, str)}


def store_written(git_dir: Path, written: dict[str, str]) -> None:
    """Store the record of written content atomically (mode 0600)."""
    target = git_dir / WRITTEN_FILE
    temp = git_dir / f"{WRITTEN_FILE}.tmp"
    temp.write_text(json.dumps(written, sort_keys=True), encoding="utf-8")
    temp.chmod(0o600)
    temp.replace(target)


@dataclass(frozen=True, slots=True)
class RepackRecord:
    """The result of the last repack of one repository (``REPACK_FILE``).

    ``time`` is an ISO 8601 UTC time. ``head`` is the commit of ``main`` at
    the repack. ``error`` is ``None`` after a repack that worked.
    """

    time: str
    head: str | None
    before_bytes: int
    after_bytes: int | None
    error: str | None = None

    def to_json(self) -> dict[str, Any]:
        """The record as JSON data."""
        return {
            "time": self.time,
            "head": self.head,
            "before_bytes": self.before_bytes,
            "after_bytes": self.after_bytes,
            "error": self.error,
        }


def read_repack(git_dir: Path) -> RepackRecord | None:
    """The record of the last repack, or ``None``."""
    try:
        data = json.loads((git_dir / REPACK_FILE).read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("time"), str):
        return None
    head = data.get("head")
    before = data.get("before_bytes")
    after = data.get("after_bytes")
    error = data.get("error")
    return RepackRecord(
        time=data["time"],
        head=head if isinstance(head, str) else None,
        before_bytes=before if isinstance(before, int) else 0,
        after_bytes=after if isinstance(after, int) else None,
        error=error if isinstance(error, str) else None,
    )


def store_repack(git_dir: Path, record: RepackRecord) -> None:
    """Store the record of the last repack atomically (mode 0600)."""
    target = git_dir / REPACK_FILE
    temp = git_dir / f"{REPACK_FILE}.tmp"
    temp.write_text(json.dumps(record.to_json(), sort_keys=True), encoding="utf-8")
    temp.chmod(0o600)
    temp.replace(target)


def git_size(git_dir: Path) -> int:
    """The sum of the sizes of the regular files of ``git_dir``, in bytes.

    The walk uses ``lstat`` and follows no symlink. A file that goes away
    during the walk counts as zero.
    """
    total = 0
    stack = [git_dir]
    while stack:
        folder = stack.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISDIR(info.st_mode):
                stack.append(Path(entry.path))
            elif stat.S_ISREG(info.st_mode):
                total += info.st_size
    return total


def _older_than(time: str, now: datetime, age: timedelta) -> bool:
    """True when the ISO 8601 ``time`` is at least ``age`` before ``now``,
    or is not a valid time."""
    try:
        return now - datetime.fromisoformat(time) >= age
    except ValueError, TypeError:
        return True


async def _new_commits(git: Git, old: str | None, head: str) -> int:
    """The count of the commits of the branch of ``git`` after ``old``. All
    commits count when ``old`` is ``None`` or is not on the branch."""
    if old == head:
        return 0
    if old is None:
        return int((await git.text("rev-list", "--count", git.ref)).strip() or 0)
    try:
        count = await git.text("rev-list", "--count", f"{old}..{git.ref}")
    except GitError:
        count = await git.text("rev-list", "--count", git.ref)
    return int(count.strip() or 0)


def _mkdir_app(path: Path) -> None:
    """Make an app folder with mode 0700."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)


class RepoService:
    """Makes the repository of each code agent and keeps its protected files."""

    def __init__(
        self,
        db: Database,
        root: Path,
        *,
        owner: OwnerSource | None = None,
        git: Callable[[RepoPaths], Git] | None = None,
        envs: EnvStore | None = None,
    ) -> None:
        self._db = db
        self._root = root
        self._owner = owner
        self._factory = git or (lambda p: Git(p.git_dir, p.tree, p.home))
        # Called with the agent ID after each commit that moves ``main``
        # (TASK-66.11: ``RemotePusher.nudge``). It must not block.
        self.on_commit: Callable[[str], None] | None = None
        self._reader = AgentReader(db)
        self._envs = envs or EnvStore(db)
        self._locks: dict[str, asyncio.Lock] = {}
        # The accepted bytes of the guarded paths of an agent (TASK-109,
        # ``GuardChecker.view``). ``None``: no guard; the consumers read the
        # tree. It takes no lock, so a caller may hold the repository lock.
        self.accepted: Callable[[str], Awaitable[accepted.AcceptedView]] | None = None

    async def accepted_view(self, agent_id: str) -> accepted.AcceptedView | None:
        """The accepted view of ``agent_id``, or ``None`` with no guard.
        Raise ``AcceptedUnavailableError`` when the app cannot read it."""
        if self.accepted is None:
            return None
        try:
            return await self.accepted(agent_id)
        except Exception as err:
            msg = f"the accepted snapshot cannot be read: {err}"
            raise accepted.AcceptedUnavailableError(msg) from err

    @property
    def database(self) -> Database:
        """The app database."""
        return self._db

    @property
    def root(self) -> Path:
        """The repository root."""
        return self._root

    def paths(self, agent_id: str) -> RepoPaths:
        """The folders of the repository of ``agent_id``."""
        base = self._root / agent_id
        return RepoPaths(base, base / TREE_DIR, base / GIT_DIR, self._root / HOME_DIR)

    def git(self, agent_id: str) -> Git:
        """The hardened git runner of the repository of ``agent_id``."""
        return self._git(self.paths(agent_id))

    def _git(self, paths: RepoPaths) -> Git:
        """The git runner of ``paths``. Each commit that it makes calls
        ``on_commit`` with the agent ID."""
        git = self._factory(paths)
        agent_id = paths.base.name
        git.on_commit = lambda _sha: self._committed(agent_id)
        return git

    def _committed(self, agent_id: str) -> None:
        if self.on_commit is not None:
            self.on_commit(agent_id)

    async def push_state(self, agent_id: str) -> PushState | None:
        """The stored push state of ``agent_id`` (TASK-66.11), or ``None``
        when the repository has never had a remote."""
        git_dir = self.paths(agent_id).git_dir
        if not await asyncio.to_thread((git_dir / PUSH_FILE).is_file):
            return None
        return await asyncio.to_thread(load_state, git_dir)

    def lock(self, agent_id: str) -> asyncio.Lock:
        """The repository lock of ``agent_id``. The app holds it only for git
        commands and for the copy of a reload (design-code-first 9.4)."""
        return self._lock(agent_id)

    async def owner_of(self, agent_id: str) -> int | None:
        """The outer UID of ``agent_id`` for files that the app writes into
        the tree, or ``None`` (the files keep the UID of the app)."""
        return await self._owner(agent_id) if self._owner is not None else None

    async def approved_files(self, agent: Agent) -> dict[str, bytes]:
        """The approved content of each protected file of ``agent``."""
        return protected_files(await self._envs.ensure(agent.id))

    async def operator_instructions(self, agent: Agent) -> str:
        """The operator instructions of ``agent``: the operator section of
        ``AGENTS.md`` in ``main`` (TASK-109). The section counts only when
        it holds the text that the sync wrote last. Else, and for an agent
        with no repository, the text of the definition. A missing or
        damaged section never reads as empty."""
        fallback = agent.definition.operator_instructions or ""
        paths = self.paths(agent.id)
        # The stat runs in a thread: the guard calls this at each check.
        if not await asyncio.to_thread(paths.git_dir.exists):
            return fallback
        git = self._git(paths)
        try:
            data = await git.blob(AGENTS_MD)
        except GitError:
            return fallback
        text = None if data is None else operator_section(data)
        if text is None:
            return fallback
        written = await asyncio.to_thread(read_written, paths.git_dir)
        if written.get(OPERATOR_PART) != _sha256(text.encode()):
            return fallback
        return text

    def _lock(self, agent_id: str) -> asyncio.Lock:
        lock = self._locks.get(agent_id)
        if lock is None:
            lock = self._locks[agent_id] = asyncio.Lock()
        return lock

    async def ensure_brain(self, agent_id: str) -> Path:
        """Make or check the brain folder of the tree of ``agent_id``
        (``repos/brain.py``). Return the history folder. Raise
        ``brain.BrainError``."""
        return await asyncio.to_thread(brain.ensure, self.paths(agent_id).tree)

    def brain_git(self, agent_id: str) -> Git:
        """The git runner of the brain repository of ``agent_id``
        (``repos/brain_repo.py``): bare, with the branch ``brain``, and no
        ``on_commit`` callback (a brain commit pushes nothing)."""
        paths = self.paths(agent_id)
        return self._factory(paths).sibling(
            paths.brain_dir, ref=brain_repo.BRAIN_REF, bare=True
        )

    async def _ensure_brain_repo(self, agent_id: str) -> Git:
        """Make the brain repository of ``agent_id`` when it does not exist,
        and write its alternates file. The caller holds the repository
        lock."""
        paths = self.paths(agent_id)
        git = self.brain_git(agent_id)
        async with GIT_WRITES.write():
            fresh = await asyncio.to_thread(brain_repo.prepare_dir, paths.brain_dir)
        if fresh:
            await git.init()
        await self._clear_brain_stale(agent_id)
        async with GIT_WRITES.write():
            await asyncio.to_thread(brain_repo.write_alternates, paths.brain_dir)
        return git

    async def _clear_brain_stale(self, agent_id: str) -> None:
        """Remove the stale lock files and temporary files of an interrupted
        write in the brain repository (``brain_repo.clear_stale``). The
        caller holds the repository lock. As ``_clear_agent_stale``, it
        waits for the write gate only when a file exists."""
        brain_dir = self.paths(agent_id).brain_dir
        if not await asyncio.to_thread(brain_repo.find_stale, brain_dir):
            return
        async with GIT_WRITES.write():
            removed = await asyncio.to_thread(brain_repo.clear_stale, brain_dir)
        if removed:
            _LOG.warning(
                "code agent %s: removed stale files of the brain repository: %s",
                agent_id,
                ", ".join(removed),
            )

    async def _clear_agent_stale(self, agent_id: str) -> None:
        """Remove the stale git lock files of an interrupted write in the
        agent repository (``stale.AGENT_LOCKS``, TASK-227). The caller holds
        the repository lock. The sync runs it, and each commit of the agent
        runs the sync first.

        It looks for the files first, with no write gate. Only when one
        exists does it wait for the gate: so a sync during a backup pause
        (each turn start) does not wait for the end of the backup."""
        git_dir = self.paths(agent_id).git_dir
        if not await asyncio.to_thread(stale.find_stale, git_dir, stale.AGENT_LOCKS):
            return
        async with GIT_WRITES.write():
            removed = await asyncio.to_thread(
                stale.clear_stale, git_dir, stale.AGENT_LOCKS
            )
        if removed:
            _LOG.warning(
                "code agent %s: removed stale lock files of the agent repository: %s",
                agent_id,
                ", ".join(removed),
            )

    async def brain_head(self, agent_id: str) -> str | None:
        """The last commit of the brain branch of ``agent_id``, or ``None``."""
        paths = self.paths(agent_id)
        if not await asyncio.to_thread((paths.brain_dir / "HEAD").is_file):
            return None
        async with self._lock(agent_id):
            return await self.brain_git(agent_id).head()

    async def brain_runs(self, agent_id: str) -> set[str]:
        """The names of the run folders of the history that ``main`` or the
        brain branch holds (with their ``run.json``)."""
        main = await self.brain_held(agent_id)
        kept = await self.brain_held(agent_id, branch="brain")
        return set(main) | set(kept)

    async def brain_held(
        self, agent_id: str, branch: str = "main"
    ) -> dict[str, dict[str, int]]:
        """For each run folder of the history that ``branch`` holds (with
        its ``run.json``): the path and the blob size of each file of the
        run in that branch. ``branch`` is ``main`` of the agent repository,
        or ``brain`` of the brain repository. ``brain.lacking`` compares it
        with the tree (TASK-134)."""
        paths = self.paths(agent_id)
        if branch == "brain":
            if not paths.brain_dir.exists():
                return {}
            git = self.brain_git(agent_id)
        else:
            if not paths.git_dir.exists():
                return {}
            git = self._git(paths)
        async with self._lock(agent_id):
            if await git.head() is None:
                return {}
            out = await git.run(
                "ls-tree",
                "-r",
                "-z",
                "-l",
                "--full-tree",
                git.ref,
                "--",
                f":(literal){brain.HISTORY_DIR}",
            )
        return _held_runs(out)

    async def commit_brain(
        self, agent_id: str, message: str, runs: Collection[str] | None = None
    ) -> str | None:
        """Commit the brain folder of ``agent_id`` to the brain branch with
        the author ``app`` (design-code-first 5.3, TASK-200). Return the new
        commit SHA, or ``None`` when the brain branch already holds the
        brain files. Raise ``brain.BrainError`` when the folder is not a
        folder of the app or holds too many files or bytes: the app then
        commits nothing. Each brain file that the read skips gets the
        repository event ``brain_file_skipped``, and keeps the bytes of the
        brain branch.

        ``main`` gets no commit. The first commit of the brain branch starts
        from the brain folder of ``main``: an agent of an earlier version
        has its brain there, and the brain repository reads those objects
        through its alternate object store. A path that the read refused
        stays in the commit: only a path that the tree no longer has
        leaves it. Raise ``GitError``.

        With ``runs``, the commit holds only the files of those run folders
        of the history, and removes no path. The batches of old runs use it
        (``ConversationRunner._commit_brain``).
        """
        paths = self.paths(agent_id)
        if not paths.git_dir.exists():
            return None
        main = self._git(paths)
        async with self._lock(agent_id):
            if await main.head() is None:
                return None
            git = await self._ensure_brain_repo(agent_id)
            seed: tuple[str, str] | None = None
            if await git.head() is None:
                tracked, known = await _brain_of_main(main)
                seed = (f"{brain.BRAIN_DIR}/", await _brain_tree(main))
            else:
                tracked, known = await _brain_of_main(git)
            # The read keeps only the bytes that the branch lacks (TASK-192):
            # a full commit reads each brain file, and most of them do not
            # change from one turn to the next.
            read = await asyncio.to_thread(brain.files, paths.tree, runs, known)
            removed: list[str] = []
            if runs is None:
                gone = tracked - set(read.found) - read.same
                removed = sorted(
                    await asyncio.to_thread(
                        lambda: [p for p in gone if brain.missing(paths.tree, p)]
                    )
                )
            sha = await git.commit_files(
                APP, message, read.found, removed=removed, executable=(), seed=seed
            )
        if read.skipped:
            await self._record_skipped(agent_id, read.skipped)
        return sha

    async def brain_for_main(
        self, agent_id: str, git: Git
    ) -> tuple[dict[str, bytes], list[str]]:
        """The brain files of the tree that ``main`` lacks, and the brain
        paths of ``main`` that the tree no longer has: the brain part of a
        commit of the agent (TASK-200). The caller holds the repository
        lock. Each skipped file gets ``brain_file_skipped`` and keeps the
        bytes of ``main``. Raise ``brain.BrainError``."""
        tree = self.paths(agent_id).tree
        tracked, known = await _brain_of_main(git)
        read = await asyncio.to_thread(brain.files, tree, None, known)
        gone = tracked - set(read.found) - read.same
        removed = sorted(
            await asyncio.to_thread(lambda: [p for p in gone if brain.missing(tree, p)])
        )
        if read.skipped:
            await self._record_skipped(agent_id, read.skipped)
        return read.found, removed

    async def _record_skipped(
        self, agent_id: str, skipped: list[tuple[str, str]]
    ) -> None:
        now = _now()
        rows = [
            (agent_id, BRAIN_SKIPPED, path, json.dumps({"reason": reason}), now)
            for path, reason in skipped
        ]

        def insert(conn: Any) -> None:
            conn.executemany(
                "INSERT INTO code_repo_events (agent_id, kind, path, detail, "
                "created_at) VALUES (?, ?, ?, ?, ?)",
                rows,
            )

        await self._db.run(insert)

    async def sync(self, agent_id: str) -> SyncReport | None:
        """Make the repository if needed, then sync the protected files.

        It reads the current definition in the lock. It returns ``None``
        for a deleted agent and for an agent that is not a code agent: it
        then touches no file and runs no git.
        """
        async with self._lock(agent_id):
            agent = await self._reader.get(agent_id)
            if agent is None or not has(agent.definition, Feature.REPOSITORY):
                return None
            paths = self.paths(agent_id)
            git = self._git(paths)
            owner = await self._owner(agent_id) if self._owner is not None else None
            created = False
            # The first sync stores a copy of the base template (TASK-66.3).
            approved = protected_files(await self._envs.ensure(agent_id))
            if paths.git_dir.is_dir():
                await self._clear_agent_stale(agent_id)
            if not paths.git_dir.exists() or await git.head() is None:
                await self._create(agent, paths, git, owner, approved)
                created = True
            restored, commit = await self._sync(agent, paths, git, owner, approved)
            return SyncReport(created, restored, commit, await git.head())

    async def _create(
        self,
        agent: Agent,
        paths: RepoPaths,
        git: Git,
        owner: int | None,
        approved: dict[str, bytes],
    ) -> None:
        def prepare() -> None:
            _mkdir_app(self._root)
            _mkdir_app(paths.home)
            _mkdir_app(paths.base)
            _mkdir_app(paths.git_dir)
            prepare_root(paths.tree, owner)

        await asyncio.to_thread(prepare)
        await git.init()

        def write() -> None:
            info = paths.git_dir / "info"
            _mkdir_app(info)
            (info / "exclude").write_bytes(GIT_EXCLUDES)
            files = layout_files(agent.definition, _env_of(approved))
            for path, data in files.items():
                write_file(paths.tree, path, data, owner)

        await asyncio.to_thread(write)
        await git.commit(APP, "Create the agent repository")
        _LOG.info("made the repository of code agent %s", agent.id)

    async def _sync(
        self,
        agent: Agent,
        paths: RepoPaths,
        git: Git,
        owner: int | None,
        approved_files: dict[str, bytes],
    ) -> tuple[tuple[Restored, ...], str | None]:
        restored: list[Restored] = []
        changed: list[str] = []
        written = await asyncio.to_thread(read_written, paths.git_dir)
        # The caller holds the repository lock: main stays the same until
        # the commit below.
        in_main = await git.blobs(
            dict.fromkeys((*approved_files, AGENT_TOML, AGENTS_MD, *OLD_PATHS))
        )
        for path, approved in approved_files.items():
            committed = in_main[path]
            current = await asyncio.to_thread(read_file, paths.tree, path, READ_LIMIT)
            if current != approved:
                ours = written.get(path)
                if isinstance(current, Refusal):
                    data = current.data
                    if (
                        data is not None
                        and data not in {approved, committed}
                        and _sha256(data) != ours
                    ):
                        # The bytes changed too: say that first.
                        restored.append(Restored(path, "changed", (current.reason,)))
                    else:
                        restored.append(Restored(path, current.reason))
                elif current != committed and _sha256(current) != ours:
                    restored.append(Restored(path, "changed"))
                # Record the content before the write: a crash after the
                # write then finds the record (note N2).
                if written.get(path) != _sha256(approved):
                    written[path] = _sha256(approved)
                    await asyncio.to_thread(store_written, paths.git_dir, written)
                await asyncio.to_thread(write_file, paths.tree, path, approved, owner)
            if committed != approved:
                changed.append(path)
        if restored:
            await self._record(agent.id, restored, approved_files)
        # The writes of the app are accepted (TASK-109): the diff check of
        # the guarded paths never sees them as a change of the agent.
        edits: dict[str, Callable[[bytes | None], bytes | None]] = {
            path: functools.partial(_same, data)
            for path, data in approved_files.items()
        }
        parts, removed, part_events = await self._sync_parts(
            agent, paths, in_main, owner, written, approved_files, edits
        )
        await accepted.update(git, paths.git_dir, edits)
        if part_events:
            await self._record_parts(agent.id, part_events)
        commit = None
        files = {path: approved_files[path] for path in changed} | parts
        if files or removed:
            # The commit holds the approved bytes, not the bytes in the tree.
            commit = await git.commit_files(
                OPERATOR,
                f"Apply the agent definition version {agent.version}",
                files,
                removed=removed,
            )
        await asyncio.to_thread(self._drop_old, paths, written)
        await self._repair_index(
            agent.id, git, (*approved_files, AGENT_TOML, AGENTS_MD)
        )
        return tuple(restored), commit

    async def _sync_parts(  # noqa: PLR0913, PLR0917 - one argument for each part of the sync
        self,
        agent: Agent,
        paths: RepoPaths,
        in_main: dict[str, bytes | None],
        owner: int | None,
        written: dict[str, str],
        approved: dict[str, bytes],
        edits: dict[str, Callable[[bytes | None], bytes | None]],
    ) -> tuple[dict[str, bytes], list[str], list[tuple[str, str]]]:
        """Sync the rendered parts (TASK-109): the core in ``agent.toml``
        and the operator section in ``AGENTS.md``.

        For each file, the tree gets its own bytes with the current part,
        and ``main`` gets its committed bytes with the current part. So an
        uncommitted change of the agent to the rest of the file stays in
        the tree, and the operator commit holds only the part. A part in
        the tree that differs from the part that the sync wrote last is a
        change of the agent: the sync writes the part back and records the
        event ``rendered_part_restored``.

        It also removes the files of the old layout (``core.toml`` and
        ``OPERATOR.md``) from ``main``. ``in_main`` holds the committed bytes
        of each of these files. Return the files to commit, the
        paths to remove from ``main`` and the events (path, reason). It
        adds to ``edits`` the change of the accepted bytes of each file: the
        same part in the accepted bytes.
        """
        definition = agent.definition
        operator = definition.operator_instructions
        core_text = core_block(definition)
        core_want = core_of(core_text.encode())
        layout = layout_files(definition, _env_of(approved))

        def render_core(data: bytes) -> bytes:
            # The old trigger names go too (TASK-160), and the runtime
            # settings move from the old core into [runtime] once
            # (TASK-82.2): accepted app writes, in the same commit as the
            # core.
            return with_core(add_runtime(rewrite_triggers(data)), definition)

        def render_operator(data: bytes) -> bytes:
            return with_operator(data, operator)

        renders: dict[
            str,
            tuple[str, Callable[[bytes], bytes], Callable[[bytes], object], object],
        ] = {
            AGENT_TOML: (CORE_PART, render_core, core_of, core_want),
            AGENTS_MD: (
                OPERATOR_PART,
                render_operator,
                operator_section,
                operator or "",
            ),
        }
        commit: dict[str, bytes] = {}
        events: list[tuple[str, str]] = []
        for path, (key, render, part_of, want) in renders.items():
            want_sha = _part_sha(want)
            committed = in_main[path]
            # The agent owns the file and its mode.
            current = await asyncio.to_thread(
                functools.partial(read_file, any_mode=True),
                paths.tree,
                path,
                READ_LIMIT,
            )
            base = committed if committed is not None else layout[path]
            try:
                committed_new = render(base)
            except SpliceError:
                committed_new = layout[path]
            reason: str | None = None
            # The file belongs to the agent. A file that the app cannot read
            # (a link, a folder) or cannot change (not valid TOML) stays as
            # it is: the readers refuse it, and the agent repairs it.
            tree_new: bytes | None = None
            if not isinstance(current, Refusal):
                with contextlib.suppress(SpliceError):
                    tree_new = render(current)
                if tree_new is not None:
                    part = part_of(current)
                    if part != want:
                        ours = written.get(key)
                        if ours is None:
                            # The first rendering (a new file, or the
                            # migration of the old layout): no event.
                            pass
                        elif part is None:
                            reason = "damaged"
                        elif _part_sha(part) != ours:
                            reason = "changed"
            if reason is not None and committed is not None:
                events.append((path, reason))
            if written.get(key) != want_sha:
                written[key] = want_sha
                await asyncio.to_thread(store_written, paths.git_dir, written)
            if tree_new is not None and current != tree_new:
                await asyncio.to_thread(write_file, paths.tree, path, tree_new, owner)
            if committed != committed_new:
                commit[path] = committed_new
            edits[path] = functools.partial(_rendered, render, committed_new)
        removed = [p for p in OLD_PATHS if in_main[p] is not None]
        return commit, removed, events

    @staticmethod
    def _drop_old(paths: RepoPaths, written: dict[str, str]) -> None:
        """Remove the files of the old layout from the tree, when they hold
        the bytes that the sync wrote, and forget their record."""
        changed = False
        for path in OLD_PATHS:
            current = read_file(paths.tree, path, READ_LIMIT, any_mode=True)
            ours = written.get(path)
            if (
                isinstance(current, bytes)
                and ours is not None
                and _sha256(current) == ours
            ):
                with contextlib.suppress(OSError):
                    (paths.tree / path).unlink()
            if path in written and not (paths.tree / path).exists():
                written.pop(path)
                changed = True
        if changed:
            store_written(paths.git_dir, written)

    async def _record_parts(self, agent_id: str, events: list[tuple[str, str]]) -> None:
        now = _now()
        rows = [
            (agent_id, PART_RESTORED, path, json.dumps({"reason": reason}), now)
            for path, reason in events
        ]
        for path, reason in events:
            _LOG.warning(
                "code agent %s: wrote back the rendered part of %s (%s)",
                agent_id,
                path,
                reason,
            )

        def insert(conn: Any) -> None:
            conn.executemany(
                "INSERT INTO code_repo_events (agent_id, kind, path, detail, "
                "created_at) VALUES (?, ?, ?, ?, ?)",
                rows,
            )

        await self._db.run(insert)

    async def _repair_index(
        self, agent_id: str, git: Git, paths: tuple[str, ...]
    ) -> None:
        """Make the index entry of each protected file name the blob of
        ``main``. A failure here does not fail the sync: the next sync
        tries again."""
        try:
            repaired = await git.repair_index(paths)
        except GitError as err:
            _LOG.warning(
                "code agent %s: cannot check the index of the protected files: %s",
                agent_id,
                err,
            )
            return
        if repaired:
            _LOG.warning(
                "code agent %s: the index held an old blob of %s; updated it",
                agent_id,
                ", ".join(repaired),
            )

    async def _record(
        self, agent_id: str, restored: list[Restored], approved: dict[str, bytes]
    ) -> None:
        now = _now()
        rows = [
            (
                agent_id,
                RESTORED,
                item.path,
                json.dumps(
                    {
                        "reason": item.reason,
                        **({"also": list(item.also)} if item.also else {}),
                        "approved_sha256": hashlib.sha256(
                            approved[item.path]
                        ).hexdigest(),
                    }
                ),
                now,
            )
            for item in restored
        ]
        for item in restored:
            _LOG.warning(
                "code agent %s: restored the protected file %s (%s)",
                agent_id,
                item.path,
                item.reason,
            )

        def insert(conn: Any) -> None:
            conn.executemany(
                "INSERT INTO code_repo_events (agent_id, kind, path, detail, "
                "created_at) VALUES (?, ?, ?, ?, ?)",
                rows,
            )

        await self._db.run(insert)

    async def git_size(self, agent_id: str) -> int:
        """The git size of the repository of ``agent_id`` in bytes: the git
        directory and the brain repository."""
        paths = self.paths(agent_id)

        def measure() -> int:
            return git_size(paths.git_dir) + git_size(paths.brain_dir)

        return await asyncio.to_thread(measure)

    async def repack_record(self, agent_id: str) -> RepackRecord | None:
        """The record of the last repack of ``agent_id``, or ``None``."""
        return await asyncio.to_thread(read_repack, self.paths(agent_id).git_dir)

    async def repack_due(self, agent_id: str, now: datetime, *, quiet: bool) -> bool:
        """True when the repository of ``agent_id`` needs a repack.

        A repository needs one when ``main`` has at least
        ``REPACK_COMMITS`` commits that the last repack did not see (all
        commits of ``main`` before the first repack). At the
        quiet hour (``quiet``), it also needs one when the last repack is
        older than ``REPACK_DAY``, or when it had none. A repository with
        no commit needs none.
        """
        paths = self.paths(agent_id)
        if not paths.git_dir.is_dir():
            return False
        git = self._git(paths)
        head = await git.head()
        if head is None:
            return False
        record = await asyncio.to_thread(read_repack, paths.git_dir)
        if record is None:
            return quiet or await _new_commits(git, None, head) >= REPACK_COMMITS
        if await _new_commits(git, record.head, head) >= REPACK_COMMITS:
            return True
        return quiet and _older_than(record.time, now, REPACK_DAY)

    async def repack(self, agent_id: str) -> RepackRecord | None:
        """Repack the git directory of ``agent_id`` under the repository
        lock (``Git.repack``). Return the new record, or ``None`` for an
        agent with no repository. A failed repack stores a record with its
        error and raises ``GitError``."""
        paths = self.paths(agent_id)
        if not paths.git_dir.is_dir():
            return None
        git = self._git(paths)
        async with self._lock(agent_id):
            before = await asyncio.to_thread(git_size, paths.git_dir)
            head = await git.head()
            try:
                await git.repack()
            except GitError as err:
                record = RepackRecord(_now(), head, before, None, str(err)[:500])
                await asyncio.to_thread(store_repack, paths.git_dir, record)
                raise
            after = await asyncio.to_thread(git_size, paths.git_dir)
            record = RepackRecord(_now(), head, before, after)
            await asyncio.to_thread(store_repack, paths.git_dir, record)
        _LOG.info(
            "code agent %s: repacked the git directory, %d to %d bytes",
            agent_id,
            before,
            after,
        )
        return record

    async def maintain_brain(
        self, agent_id: str, now: datetime, *, quiet: bool, behind: bool = False
    ) -> RepackRecord | None:
        """Repack the brain repository of ``agent_id`` when it is due, as
        ``repack_due`` says for ``main``: after ``REPACK_COMMITS`` new brain
        commits, or once a day at the quiet hour. The repack keeps the
        objects of the agent repository out of the brain pack (``-l``).

        Above the squash bound (``brain_repo.squash_due``), it first
        replaces the brain branch with one commit of its last tree, then
        drops the old objects within ``brain_repo.SQUASH_SECONDS``, and
        records the repository event ``brain_squashed``. With ``behind`` (a
        remote with push on has not got the brain head), the squash waits for
        the push up to ``brain_repo.SQUASH_HARD_BYTES``. Above that cap it
        runs anyway, and the event has ``unpushed``. A failed squash
        (a ``GitError``, or an ``OSError`` of a state write) records no
        event: it stores its error and the time of the next try in the
        squash state (``brain_repo.SquashState``). Until that time, the
        pass does not squash. After a squash moved the branch, a new try
        never squashes again, also after new turns: it only repeats the
        repack, and the event gives the commit count of the first squash.

        Return the new record, or ``None`` when no repack ran. A failed
        repack stores a record with its error and raises ``GitError``."""
        paths = self.paths(agent_id)
        if not await asyncio.to_thread((paths.brain_dir / "HEAD").is_file):
            return None
        git = self.brain_git(agent_id)
        async with self._lock(agent_id):
            head = await git.head()
            if head is None:
                return None
            await self._clear_brain_stale(agent_id)
            record = await asyncio.to_thread(read_repack, paths.brain_dir)
            commits = await _new_commits(git, None, head)
            before = await asyncio.to_thread(git_size, paths.brain_dir)
            state = await asyncio.to_thread(brain_repo.read_squash, paths.brain_dir)
            over = brain_repo.squash_due(before) and not state.waits(now)
            # A squash that moved the branch (``pending``) always ends.
            squash = over and (
                state.pending > 0 or brain_repo.squash_due(before, behind=behind)
            )
            if over and not squash:
                _LOG.info(
                    "code agent %s: the brain squash waits for the push to the "
                    "remote (%d bytes, hard cap %d)",
                    agent_id,
                    before,
                    brain_repo.SQUASH_HARD_BYTES,
                )
            seen = (
                commits
                if record is None
                else await _new_commits(git, record.head, head)
            )
            stale = record is None or _older_than(record.time, now, REPACK_DAY)
            due = squash or seen >= REPACK_COMMITS or (quiet and stale)
            if not due:
                return None
            try:
                if squash and state.pending == 0 and commits > 1:
                    head = await git.squash(APP, "Squash the brain history")
                    state = state.moved(commits)
                    await asyncio.to_thread(
                        brain_repo.store_squash, paths.brain_dir, state
                    )
                if squash:
                    await git.repack(
                        brain_repo.SQUASH_SECONDS, local=True, drop_unreachable=True
                    )
                else:
                    await git.repack(local=True)
            except (GitError, OSError) as err:
                await self._brain_repack_failed(
                    agent_id,
                    head,
                    before,
                    err,
                    state=state if squash else None,
                    now=now,
                )
                raise
            after = await asyncio.to_thread(git_size, paths.brain_dir)
            done = RepackRecord(_now(), head, before, after)
            await asyncio.to_thread(store_repack, paths.brain_dir, done)
            if squash:
                await asyncio.to_thread(
                    brain_repo.store_squash, paths.brain_dir, brain_repo.SquashState()
                )
        if squash:
            facts = brain_repo.Squash(
                state.pending or commits, before, after, unpushed=behind
            )
            _LOG.warning(
                "code agent %s: squashed the brain branch (%d commits, %d to %d "
                "bytes)%s",
                agent_id,
                facts.commits,
                before,
                after,
                "; the remote did not get all of this history" if behind else "",
            )
            await self._record_event(
                agent_id, brain_repo.BRAIN_SQUASHED, brain.BRAIN_DIR, facts.detail()
            )
        return done

    async def _brain_repack_failed(  # noqa: PLR0913 - the facts of the failure
        self,
        agent_id: str,
        head: str | None,
        before: int,
        err: Exception,
        *,
        state: brain_repo.SquashState | None,
        now: datetime,
    ) -> None:
        """Store the record of a failed repack of the brain repository and,
        for a squash (``state``), the back-off. A failure of these writes
        is only logged: the caller raises ``err``."""
        brain_dir = self.paths(agent_id).brain_dir
        failed = RepackRecord(_now(), head, before, None, str(err)[:500])
        try:
            await asyncio.to_thread(store_repack, brain_dir, failed)
            if state is not None:
                state = state.failed(now, str(err))
                await asyncio.to_thread(brain_repo.store_squash, brain_dir, state)
        except OSError:
            _LOG.exception("code agent %s: cannot store the failed repack", agent_id)
            return
        if state is not None:
            _LOG.warning(
                "code agent %s: the squash of the brain branch failed "
                "(%d in a row); the next try is at %s: %s",
                agent_id,
                state.failures,
                state.retry_at,
                err,
            )

    async def brain_failed(
        self, agent_id: str, message: str, err: brain.BrainError
    ) -> None:
        """Record ``brain_commit_failed`` for a brain read that a bound of
        ``brain.files`` refused (TASK-130, TASK-200)."""
        await self._record_event(
            agent_id,
            brain.BRAIN_FAILED,
            brain.BRAIN_DIR,
            {
                "commit": message[:200],
                "error": str(err)[:2000],
                "limit_bytes": brain.MAX_TOTAL_BYTES,
                "limit_files": brain.MAX_FILES,
            },
        )

    async def _record_event(
        self, agent_id: str, kind: str, path: str, detail: dict[str, Any]
    ) -> None:
        """Record one repository event. A failure is only logged."""
        row = (agent_id, kind, path, json.dumps(detail), _now())
        try:
            await self._db.run(
                lambda conn: conn.execute(
                    "INSERT INTO code_repo_events (agent_id, kind, path, detail, "
                    "created_at) VALUES (?, ?, ?, ?, ?)",
                    row,
                )
            )
        except Exception:
            _LOG.exception("code agent %s: cannot record the event %s", agent_id, kind)

    async def events(self, agent_id: str) -> list[dict[str, Any]]:
        """The repository events of ``agent_id``, oldest first."""

        def select(conn: Any) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT id, kind, path, detail, created_at FROM code_repo_events "
                "WHERE agent_id = ? ORDER BY id",
                (agent_id,),
            ).fetchall()
            return [
                {
                    "id": r[0],
                    "kind": r[1],
                    "path": r[2],
                    "detail": json.loads(r[3]),
                    "created_at": r[4],
                }
                for r in rows
            ]

        return await self._db.run(select)
