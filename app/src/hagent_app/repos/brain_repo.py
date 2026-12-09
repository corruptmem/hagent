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
when the brain repository holds more than ``SQUASH_BYTES`` bytes or the
brain branch more than ``SQUASH_COMMITS`` commits, the app replaces the
branch with one commit of its last tree and removes the old objects. A run
that the prune removed from the tree and that ``main`` does not hold is
then lost.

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
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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
# The bounds of the squash. Both are far above normal use: a turn adds one
# commit and the new run files.
SQUASH_BYTES = 2 * 1024 * 1024 * 1024
SQUASH_COMMITS = 50_000
_DIR_MODE = 0o700
# The files of an interrupted write: the lock files of git and the
# temporary files of the app (``clear_stale``).
_STALE_FILES = (
    "HEAD.lock",
    "config.lock",
    "packed-refs.lock",
    f"{BRAIN_REF}.lock",
    "objects/info/alternates.tmp",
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


def clear_stale(brain_dir: Path) -> list[str]:
    """Remove the lock files and the temporary files that an interrupted
    write left in the brain repository ``brain_dir``, and return their
    paths (relative to ``brain_dir``). The caller holds the repository
    lock: no write of the app runs, so each such file is stale. It runs in
    a thread."""
    found = [brain_dir / name for name in _STALE_FILES]
    found += sorted(brain_dir.glob(_STALE_PATTERN))
    removed: list[str] = []
    for path in found:
        if path.is_file() and not path.is_symlink():
            path.unlink(missing_ok=True)
            removed.append(path.relative_to(brain_dir).as_posix())
    return removed


@dataclass(frozen=True, slots=True)
class Squash:
    """The facts of one squash: the commits and the bytes before and after."""

    commits: int
    before_bytes: int
    after_bytes: int

    def detail(self) -> dict[str, Any]:
        """The ``detail`` of the repository event ``brain_squashed``."""
        return {
            "commits": self.commits,
            "before_bytes": self.before_bytes,
            "after_bytes": self.after_bytes,
            "limit_bytes": SQUASH_BYTES,
            "limit_commits": SQUASH_COMMITS,
        }


def squash_due(size: int, commits: int) -> bool:
    """True when the brain repository of ``size`` bytes with ``commits``
    commits on the brain branch needs a squash."""
    return size > SQUASH_BYTES or commits > SQUASH_COMMITS


def dumps(value: Any) -> str:
    """The JSON text of an event detail."""
    return json.dumps(value, sort_keys=True)
