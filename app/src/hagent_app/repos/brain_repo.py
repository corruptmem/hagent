"""The brain repository of a code agent (TASK-200, design-code-first 5.3).

The **brain repository** is a bare git repository beside the git directory
of the agent: ``<agent folder>/brain/``. Only the app writes it. The
sandbox never sees it, and no tool of the agent names it. Its one branch,
``brain`` (the **brain branch**), holds the brain folder ``.hagent/`` of
the tree:

- At the end of each run, the app commits the brain folder to the brain
  branch (``RepoService.commit_brain``). The commit uses git plumbing
  only: ``hash-object``, a temporary index, ``commit-tree`` and
  ``update-ref``. No checkout and no index of a working tree.
- The ``main`` branch of the agent gets no commit of the app for the brain
  folder. Each commit of the agent carries the brain folder of that moment
  (``agent_git.commit``).
- The brain repository reads the objects of the agent repository through
  an alternate object store: ``objects/info/alternates`` names
  ``../../git/objects``. The path is relative, so a restore of the data
  folder to another place keeps it. A blob that ``main`` holds already
  (for example a run of an earlier app commit on ``main``) needs no copy.

The direction is safe because the agent repository never removes an
object: its repack keeps the objects that no ref names
(``--keep-unreachable``), and ``gc.auto`` is off. The brain repository
can remove its own objects (the squash), and no other repository reads
them.

The **squash** (``squash_due``) is a runaway bound, far above normal use:
when the brain repository holds more than ``SQUASH_BYTES`` bytes, the app
replaces the branch with one commit of its last tree and removes the old
objects. A run that the prune removed from the tree and that ``main`` does
not hold is then lost on this host. The remote keeps it when the agent has
one (``remote_ref``). No commit count starts a squash (TASK-228): the
repository is the full brain, and a busy agent makes one brain commit a
minute (525,600 a year). The byte bound alone catches a runaway.

The squash has its own time limit (``SQUASH_SECONDS``). A failed squash
backs off (``SquashState``): the next try waits ``SQUASH_RETRY_FIRST``,
and the wait doubles with each failure in a row up to
``SQUASH_RETRY_MAX``. The state is in the file ``SQUASH_FILE`` of the
brain repository, for these reasons:

- It survives an app restart. A back-off in memory starts again at each
  start, and each try holds the repository lock up to the time limit.
- It belongs to the repository that it describes. The backup and the
  export hold it, and the delete of the agent removes it.
- The sandbox never sees the brain repository, so the agent cannot change
  it.

**Crash.** A crash of the app during a brain commit can leave these files:
loose objects that no ref names, a commit that no ref names, a temporary
index (``index.hagent-*``), a lock file of git (for example
``refs/heads/brain.lock``), or a repository that ``git init`` did not
complete. The brain branch then still names the last complete commit, and
the prune keeps each run that the branch lacks. Only the app writes the
brain repository, in one process, under the repository lock. So each lock
file and each temporary index that the app finds under that lock is
stale: ``clear_stale`` removes them before the next write, and
``prepare_dir`` runs ``git init`` again on an incomplete repository.
"""

from __future__ import annotations

import contextlib
import json
import os
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from hagent_app.repos import stale

BRAIN_GIT_DIR = "brain"
BRAIN_BRANCH = "brain"
BRAIN_REF = f"refs/heads/{BRAIN_BRANCH}"
# The alternate object store of the brain repository: the objects of the
# agent repository, relative to ``<brain>/objects``.
ALTERNATES = "../../git/objects"
# The repack record of the brain repository (``RepackRecord``).
REPACK_FILE = "hagent-repack.json"
# The repository event of a squash of the brain branch.
BRAIN_SQUASHED = "brain_squashed"
# The bound of the squash, far above normal use: a turn adds one commit and
# the new run files.
SQUASH_BYTES = 2 * 1024 * 1024 * 1024
# The hard cap of a deferred squash: while a remote with push on has not
# got the brain head, the squash waits, up to this size. Above it, the
# squash runs anyway, and its event says that history was lost.
SQUASH_HARD_BYTES = SQUASH_BYTES * 3 // 2
# The time limit of the repack of a squash. It holds the repository lock:
# a turn of the agent waits. A squash is a rare runaway event, so a long
# wait is better than a squash that never ends.
SQUASH_SECONDS = 600.0
# The back-off of a failed squash: the first wait and the longest wait.
SQUASH_RETRY_FIRST = timedelta(hours=1)
SQUASH_RETRY_MAX = timedelta(days=7)
# The squash state of the brain repository (``SquashState``).
SQUASH_FILE = "hagent-squash.json"
_ERROR_CHARS = 500
_DIR_MODE = 0o700
# The files of an interrupted write: the lock files of git and the
# temporary files of the app (``clear_stale``).
_STALE_FILES = (
    "HEAD.lock",
    "config.lock",
    "packed-refs.lock",
    f"{BRAIN_REF}.lock",
    "objects/info/alternates.tmp",
    f".{SQUASH_FILE}.tmp",
)
_STALE_PATTERN = "index.hagent-*"
# The parts of a complete repository (``prepare_dir``).
_REPO_PARTS = ("HEAD", "config", "objects", "refs")


def alternates_path(brain_dir: Path) -> Path:
    """The alternates file of the brain repository ``brain_dir``."""
    return brain_dir / "objects" / "info" / "alternates"


def write_alternates(brain_dir: Path) -> None:
    """Write the alternates file of ``brain_dir`` when it does not hold
    ``ALTERNATES``. It runs in a thread. The write is atomic."""
    target = alternates_path(brain_dir)
    text = ALTERNATES + "\n"
    with contextlib.suppress(OSError):
        if target.read_text(encoding="utf-8") == text:
            return
    target.parent.mkdir(mode=_DIR_MODE, parents=True, exist_ok=True)
    temp = target.with_name(f"{target.name}.tmp")
    temp.write_text(text, encoding="utf-8")
    temp.chmod(0o600)
    temp.replace(target)


def prepare_dir(brain_dir: Path) -> bool:
    """Make the folder of the brain repository (mode 0700). Return True
    when it holds no complete repository: no repository yet, or one that a
    crash of ``git init`` left without one of ``_REPO_PARTS``. ``git init``
    on such a folder completes it and keeps each object. It runs in a
    thread."""
    brain_dir.mkdir(mode=_DIR_MODE, exist_ok=True)
    os.chmod(brain_dir, _DIR_MODE)  # noqa: PTH101 - one call, no Path API gain
    return not all((brain_dir / part).exists() for part in _REPO_PARTS)


def find_stale(brain_dir: Path) -> list[Path]:
    """The stale files of ``clear_stale`` that exist. It only reads. It
    runs in a thread."""
    return stale.find_stale(brain_dir, _STALE_FILES, (_STALE_PATTERN,))


def clear_stale(brain_dir: Path) -> list[str]:
    """Remove the lock files and the temporary files that an interrupted
    write left in the brain repository ``brain_dir``, and return their
    paths (relative to ``brain_dir``). The caller holds the repository
    lock: no write of the app runs, so each such file is stale
    (``repos/stale.py``). It runs in a thread."""
    return stale.clear_stale(brain_dir, _STALE_FILES, (_STALE_PATTERN,))


@dataclass(frozen=True, slots=True)
class Squash:
    """The facts of one squash: the commits and the bytes before and after.
    ``unpushed`` is True when the remote did not have the brain head: the
    squash removed history that the remote never got."""

    commits: int
    before_bytes: int
    after_bytes: int
    unpushed: bool = False

    def detail(self) -> dict[str, Any]:
        """The ``detail`` of the repository event ``brain_squashed``."""
        return {
            "commits": self.commits,
            "before_bytes": self.before_bytes,
            "after_bytes": self.after_bytes,
            "limit_bytes": SQUASH_BYTES,
            "unpushed": self.unpushed,
        }


def squash_due(size: int, *, behind: bool = False) -> bool:
    """True when the brain repository of ``size`` bytes needs a squash.
    ``behind``: a remote with push on has not got the brain head. The
    squash then waits for the push, up to ``SQUASH_HARD_BYTES``."""
    return size > (SQUASH_HARD_BYTES if behind else SQUASH_BYTES)


@dataclass(frozen=True, slots=True)
class SquashState:
    """The squash state of one brain repository (``SQUASH_FILE``).

    - ``pending``: the commit count of a squash that moved the brain
      branch, while its repack has not worked yet (0: none). A new try
      never squashes again: it only repeats the repack, and the event
      ``brain_squashed`` gives this count (TASK-228).
    - ``failures``: the failed squashes in a row. ``retry_at`` (ISO 8601
      UTC) is the earliest time of the next try, and ``error`` the error
      of the last failure.
    """

    pending: int = 0
    failures: int = 0
    retry_at: str | None = None
    error: str | None = None

    def waits(self, now: datetime) -> bool:
        """True when a failed squash backs off at ``now``."""
        if self.retry_at is None:
            return False
        try:
            retry = datetime.fromisoformat(self.retry_at)
        except ValueError:
            return False
        return now < retry

    def failed(self, now: datetime, error: str) -> SquashState:
        """The state after one more failed squash at ``now``."""
        failures = self.failures + 1
        delay = min(SQUASH_RETRY_FIRST * 2 ** (failures - 1), SQUASH_RETRY_MAX)
        return replace(
            self,
            failures=failures,
            retry_at=(now + delay).isoformat(),
            error=error[:_ERROR_CHARS],
        )

    def moved(self, commits: int) -> SquashState:
        """The state after a squash of ``commits`` commits moved the brain
        branch."""
        return replace(self, pending=commits)


def remote_ref(root: str, head: str | None = None) -> str:
    """The branch of the remote that gets the brain branch (TASK-228):
    ``refs/heads/brain-<first 12 hex of the root commit>``. A squash makes a
    new root commit, so the name changes with the branch itself: no state
    file can lose it. A squashed branch is no fast-forward of the old one,
    and the push never forces, so the remote keeps the full history of
    each earlier branch. With ``head`` (a remote branch of this name that
    refused a push as no fast-forward, for example after a restore of an
    older backup), the name also gets the first 12 hex of the head."""
    name = f"{BRAIN_REF}-{root[:12]}"
    return name if head is None else f"{name}-{head[:12]}"


def read_squash(brain_dir: Path) -> SquashState:
    """The squash state of ``brain_dir``, or the empty state for a missing
    or damaged file. It runs in a thread."""
    try:
        data = json.loads((brain_dir / SQUASH_FILE).read_text(encoding="utf-8"))
    except OSError, ValueError:
        return SquashState()
    if not isinstance(data, dict):
        return SquashState()
    pending = data.get("pending")
    failures = data.get("failures")
    retry = data.get("retry_at")
    error = data.get("error")
    return SquashState(
        pending=pending if isinstance(pending, int) else 0,
        failures=failures if isinstance(failures, int) else 0,
        retry_at=retry if isinstance(retry, str) else None,
        error=error if isinstance(error, str) else None,
    )


def store_squash(brain_dir: Path, state: SquashState) -> None:
    """Write the squash state of ``brain_dir`` in one step: a new file,
    ``fsync``, then a rename. A power loss then leaves the old file or the
    new one, never an empty one. It runs in a thread."""
    path = brain_dir / SQUASH_FILE
    temp = path.with_name(f".{SQUASH_FILE}.tmp")
    data = dumps(asdict(state)).encode()
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    temp.replace(path)


def dumps(value: Any) -> str:
    """The JSON text of an event detail."""
    return json.dumps(value, sort_keys=True)
