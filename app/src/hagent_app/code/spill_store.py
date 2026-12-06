"""The spill store of the large tool results of a code turn (TASK-173).

The harness ``ToolOutputLimits`` spills a tool result above a size band: it
writes the full result to an ``OverflowStore`` and gives the model a handle
and a preview. The model reads the result back with ``read_tool_result``
and ``grep_tool_result``. hagent uses the harness ``LocalFileOverflowStore``
with a root of its own for each turn:

    <app data>/tool-output/<agent ID>/<run ID>/

Rules:

- **Scope.** The root of a store is the folder of one turn of one agent.
  The harness store resolves each handle below its root and refuses a
  handle that leaves it (``..``, an absolute path, a symlink). So a turn
  never reads a spill of another agent, or of another turn.
- **Outside the tree.** The folder is in the app data area, not in the git
  tree of the agent. The worker sandbox and the commands of the agent bind
  only the tree and the runtime (``sandbox/launcher.py``), never the app
  data area, so the shell of the agent cannot read or write a spill. The
  file tools of the agent work in its tree only.
- **Lifetime.** The runner removes the folder of a turn when the turn ends
  (``clear``). ``prune`` removes the turn folders of the agent that are
  older than ``RETENTION`` at the start of a turn: a crash can skip
  ``clear``. At app start, the component removes the spill folders of all
  agents (``clear_all``): no turn runs then, and an agent that the
  operator deleted after a crash has no next turn to prune its folder. A
  handle of an earlier turn then gets the harness answer "no
  stored tool result", and the work log (TASK-167) still holds the full
  result.
- The store makes its folders only at the first spill, so a turn with no
  spill leaves nothing.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import time
from datetime import timedelta
from typing import TYPE_CHECKING

from pydantic_ai_harness.tool_output_limits import LocalFileOverflowStore

if TYPE_CHECKING:
    from pathlib import Path

# The folder of the spill stores in the app data area.
SPILL_FOLDER = "tool-output"
# The age from which ``prune`` removes the folder of an earlier turn. The
# turns of one agent run one at a time, and ``prune`` skips the folder of the
# turn that starts, so it removes only the folders that ``clear`` missed.
RETENTION = timedelta(hours=6)

_SEGMENT = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*")


class SpillPathError(ValueError):
    """An agent ID or a run ID that is not a safe folder name."""


def _segment(value: str, what: str) -> str:
    if not _SEGMENT.fullmatch(value):
        msg = f"the {what} {value!r} is not a safe folder name"
        raise SpillPathError(msg)
    return value


def turn_folder(root: Path, agent_id: str, rid: str) -> Path:
    """The spill folder of the turn ``rid`` of ``agent_id`` below ``root``."""
    return root / _segment(agent_id, "agent ID") / _segment(rid, "run ID")


def turn_store(root: Path, agent_id: str, rid: str) -> LocalFileOverflowStore:
    """The spill store of one turn: the harness ``LocalFileOverflowStore``
    with the turn folder as its root."""
    return LocalFileOverflowStore(base_dir=turn_folder(root, agent_id, rid))


def _remove(folder: Path) -> None:
    """Remove ``folder`` and its files. A symlink is removed, not followed."""
    try:
        mode = folder.lstat().st_mode
    except FileNotFoundError:
        return
    if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
        folder.unlink(missing_ok=True)
        return
    shutil.rmtree(folder, ignore_errors=True)


def clear(root: Path, agent_id: str, rid: str) -> None:
    """Remove the spill folder of the turn ``rid`` of ``agent_id``."""
    _remove(turn_folder(root, agent_id, rid))


def clear_all(root: Path) -> None:
    """Remove the spill folders of all agents. Call it only when no turn
    runs: at app start."""
    _remove(root)


def prune(
    root: Path, agent_id: str, *, keep: str | None = None, now: float | None = None
) -> int:
    """Remove each turn folder of ``agent_id`` whose last change is older
    than ``RETENTION``, except ``keep``. Returns the count of folders
    removed."""
    folder = root / _segment(agent_id, "agent ID")
    try:
        entries = list(os.scandir(folder))
    except FileNotFoundError, NotADirectoryError:
        return 0
    cutoff = (time.time() if now is None else now) - RETENTION.total_seconds()
    removed = 0
    for entry in entries:
        if entry.name == keep:
            continue
        try:
            changed = entry.stat(follow_symlinks=False).st_mtime
        except FileNotFoundError:
            continue
        if changed < cutoff:
            _remove(folder / entry.name)
            removed += 1
    return removed
