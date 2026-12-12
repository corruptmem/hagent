"""The stale files of an interrupted git write (TASK-200, TASK-227).

A crash of the app during a git write can leave a **lock file** of git in
the git directory, for example ``refs/heads/main.lock`` (an interrupted
``update-ref``) or ``index.lock``. Git refuses each later write that needs
the same lock. So each later commit fails until a person removes the file.

Rule: only the app writes a repository of an agent, in one process, under
the repository lock (``RepoService.lock``). A read command takes no
optional lock (``GIT_OPTIONAL_LOCKS=0``, ``Git.environment``). So each
lock file that the app finds under the repository lock is stale, and
``clear_stale`` removes it before the next write.

Each repository names its own list: only files that git itself makes (and,
for the brain repository, the temporary files of the app). ``clear_stale``
removes no other file, also no symbolic link.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from hagent_app.repos.git import BRANCH_REF

# The lock files of git in the agent repository (``refs/heads/main``, the
# index, ``HEAD``, the configuration and the packed refs).
AGENT_LOCKS = (
    "index.lock",
    "HEAD.lock",
    "config.lock",
    "packed-refs.lock",
    f"{BRANCH_REF}.lock",
)


def find_stale(
    git_dir: Path, names: Sequence[str], patterns: Sequence[str] = ()
) -> list[Path]:
    """The stale files ``names`` (paths relative to ``git_dir``) and the
    files that match one of the glob ``patterns`` in ``git_dir``, when
    they exist. Only regular files count, never a symbolic link. It only
    reads, so it needs no write gate. It runs in a thread."""
    found = [git_dir / name for name in names]
    for pattern in patterns:
        found += sorted(git_dir.glob(pattern))
    return [path for path in found if path.is_file() and not path.is_symlink()]


def clear_stale(
    git_dir: Path, names: Sequence[str], patterns: Sequence[str] = ()
) -> list[str]:
    """Remove the files of ``find_stale`` and return their paths, relative
    to ``git_dir``. The caller holds the repository lock. It runs in a
    thread."""
    removed: list[str] = []
    for path in find_stale(git_dir, names, patterns):
        path.unlink(missing_ok=True)
        removed.append(path.relative_to(git_dir).as_posix())
    return removed
