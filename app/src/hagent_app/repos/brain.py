"""The brain folder of a code agent (design-code-first 5.2 and 11.3, TASK-66.18).

The repository of a code agent is a full copy of its brain. The app keeps
the parts that only the app writes in one folder at the top of the tree,
``.hagent/``:

- ``.hagent/history/``: the conversation history. The harness
  ``FileStepStore`` writes it: one folder for each turn (run), with the run
  record, the step events, the tool effects and the newest complete
  snapshot.
- ``.hagent/chat.jsonl``: the chat transcript. One JSON line for each chat
  message that a turn answered, with the reply.
- ``.hagent/plan.json``: the plan of the goal (TASK-80). A turn of an agent
  with an operator goal reads it at its start and writes it at its end, so
  the next turn sees the plan. A JSON list of the steps of the harness
  ``Planning`` capability. It holds the open plan steps and the plan steps
  that the current turn finished.
- ``.hagent/plan-archive.jsonl``: the finished plan steps (TASK-170). At
  the start of a turn, the app moves each completed or cancelled step out
  of ``plan.json`` to one JSON line here, with the time and the turn.
- ``.hagent/goal.json``: the goal of the agent (TASK-100). The agent
  distils it from the operator instructions with the goal tool
  (``code/goal.py``). Only the app writes it: the agent cannot edit it or
  mark it done.

Terms:

- **Brain path**: a tree path whose first part is ``.hagent``
  (``is_brain_path``). Only the app writes brain paths. The agent reads and
  searches them with its tree tools.

Rules:

- The app makes the folder and its subfolders as root with mode 0755. The
  outer UID of the agent then cannot make entries in them. The worker binds
  the folder read-only over ``/repo/.hagent``, so code in the sandbox cannot
  rename it away (design-code-first 7.2 point 1).
- ``ensure`` checks the folder before each turn and before each worker
  start. An entry that is not a real folder of the app (a symlink, a file,
  or a folder of the agent) moves aside to a new name. The app never
  writes through it.
- Reads go through ``repos/tree.read_file`` (design-code-first 5.4).

Operational records (the audit log, shadow writes, invocations, the cost
meter, error fingerprints, fix attempts and blocks) stay in the app
database. Nothing in this module writes them to the tree.
"""

from __future__ import annotations

import contextlib
import fnmatch
import json
import logging
import os
import secrets
import shutil
import stat
import threading
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hagent_app.repos.tree import Refusal, TreeError, blob_id, read_file

_LOG = logging.getLogger(__name__)

BRAIN_DIR = ".hagent"
HISTORY_DIR = f"{BRAIN_DIR}/history"
CHAT_FILE = f"{BRAIN_DIR}/chat.jsonl"
PLAN_FILE = f"{BRAIN_DIR}/plan.json"
# The finished plan steps (TASK-170): one JSON line for each completed or
# cancelled step that a turn moved out of ``PLAN_FILE``.
PLAN_ARCHIVE_FILE = f"{BRAIN_DIR}/plan-archive.jsonl"
# The rotated plan archive (TASK-177). When the plan archive reaches
# ``PLAN_ARCHIVE_ROTATE_BYTES``, the next append first moves it here and
# replaces the older rotated file. The reads take both files.
PLAN_ARCHIVE_ROTATED = f"{BRAIN_DIR}/plan-archive.1.jsonl"
PLAN_ARCHIVE_ROTATE_BYTES = 4 * 1024 * 1024
# The largest plan file that a turn reads.
MAX_PLAN_BYTES = 1024 * 1024
# The temporary files of ``write_plan``, in the folder of ``PLAN_FILE``.
PLAN_TEMPS = ".plan-*.tmp"
GOAL_FILE = f"{BRAIN_DIR}/goal.json"
# The largest goal file that a turn reads.
MAX_GOAL_BYTES = 1024 * 1024
# The temporary files of ``write_goal``.
GOAL_TEMPS = ".goal-*.tmp"
# The temporary file patterns of ``_write_json``, in the brain folder. The
# brain commit (``files``) skips them.
TEMP_PATTERNS: tuple[str, ...] = (PLAN_TEMPS, GOAL_TEMPS)
# The most tries of one ``_write_json`` call when its temporary file is gone
# before the rename (TASK-148).
WRITE_TRIES = 3
# The first parts of the brain paths, in lower case. The compare ignores
# case, as the protected parts do.
BRAIN_TOPS: frozenset[str] = frozenset({BRAIN_DIR})
# The mode of the brain folders: the app writes, every user reads.
FOLDER_MODE = 0o755
# The most runs (turns) that the history in the tree keeps. git keeps the
# older ones. ``TARGET_TOTAL_BYTES`` can keep fewer.
MAX_TREE_RUNS = 50
# The largest brain file that the commit reads (``file_limit``).
MAX_FILE_BYTES = 16 * 1024 * 1024
# The largest conversation snapshot file
# (``.hagent/history/<run>/snapshots/<file>``) that the commit reads
# (TASK-134). A snapshot holds the full conversation and grows with it.
# JSON compresses well: git stores a snapshot of 64 MiB in about 10 MiB,
# and a repack stores the next snapshot of the conversation as a small
# delta. One run with one snapshot at this limit fits in one batch
# (``MAX_TOTAL_BYTES``).
MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024
# The name of the snapshot folder of a run.
SNAPSHOTS_DIR = "snapshots"
# The name of the step log of a run (TASK-200, ``code/step_log.py``). It
# holds the full conversation too, so the commit reads it up to
# ``MAX_SNAPSHOT_BYTES``.
STEP_LOG_FILE = "step-log.jsonl"
# The most files of the brain folder that the commit reads.
MAX_FILES = 2_000
# The most bytes of all brain files that the commit reads.
MAX_TOTAL_BYTES = 256 * 1024 * 1024
# The size target of the brain folder (TASK-130): the prune removes the
# oldest runs until the folder holds at most this many bytes. It is below
# ``MAX_TOTAL_BYTES``, so that the next turn can add a run and the commit
# still reads the folder.
TARGET_TOTAL_BYTES = MAX_TOTAL_BYTES * 3 // 4
# The repository event of a full brain commit that ``files`` refused on a
# bound (TASK-130). The commit made no change: the tree keeps the history.
BRAIN_FAILED = "brain_commit_failed"
# The most old runs that the tree keeps while ``main`` lacks some of their
# files (TASK-134). The commit skips a file above its limit
# (``file_limit``), so such a run can never reach git in full. The prune
# keeps the newest of these runs and removes the older ones. The bound
# keeps the folder size bounded.
MAX_PARTIAL_RUNS = 3
# The repository event of an old run that the prune removed while ``main``
# lacked some of its files (TASK-134): git lost these files.
BRAIN_RUN_DROPPED = "brain_run_dropped"
# The prefix of an entry that ``ensure`` moved aside.
MOVED_PREFIX = ".hagent-moved-"


class BrainError(RuntimeError):
    """The brain folder of an agent is not usable."""


def is_brain_path(path: str) -> bool:
    """True for a tree path whose first part is the brain folder."""
    text = path.strip().removeprefix("/repo/").lstrip("/")
    return text.split("/", 1)[0].lower() in BRAIN_TOPS


def is_brain_parts(parts: Iterable[str]) -> bool:
    """True if the tree path ``parts`` starts with the brain folder."""
    for part in parts:
        return part.lower() in BRAIN_TOPS
    return False


# The harness read-only patterns of the paths that ``refuses_agent_write``
# refuses: the brain folder and each path below it.
APP_OWNED_PATTERNS: tuple[str, ...] = (BRAIN_DIR, f"{BRAIN_DIR}/**")


def refuses_agent_write(path: str) -> bool:
    """The one check of a write of the agent to an app-owned path: the
    executor, the file backend, ``git__restore`` and the harness patterns
    (``APP_OWNED_PATTERNS``) use it. Today it refuses each brain path, and
    so ``.hagent/goal.json`` (TASK-100): the agent changes its goal only
    through the goal tools. The shell cannot write the folder either: the
    worker binds it read-only, and a test copy leaves it out. TASK-109
    replaces the read-only folder; this check must then still refuse
    ``GOAL_FILE``."""
    return is_brain_path(path)


def refuses_agent_write_parts(parts: Iterable[str]) -> bool:
    """``refuses_agent_write`` for a tree path split into its parts."""
    return refuses_agent_write("/".join(parts))


def _as_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def _good_folder(info: os.stat_result) -> bool:
    if not stat.S_ISDIR(info.st_mode):
        return False
    return not _as_root() or info.st_uid == 0


def _ensure_folder(parent: Path, name: str) -> Path:
    """The folder ``name`` in ``parent``, as a real folder of the app."""
    path = parent / name
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        info = None
    if info is not None and not _good_folder(info):
        # rename never follows a symlink, so this is safe in a folder of the
        # agent.
        moved = parent / f"{MOVED_PREFIX}{secrets.token_hex(4)}"
        path.rename(moved)
        _LOG.warning("moved the entry %s that is not a brain folder to %s", path, moved)
        info = None
    if info is None:
        with contextlib.suppress(FileExistsError):
            path.mkdir(mode=FOLDER_MODE)
        info = os.lstat(path)
        if not _good_folder(info):
            msg = f"cannot make the brain folder {path}"
            raise BrainError(msg)
    if stat.S_IMODE(info.st_mode) != FOLDER_MODE:
        os.chmod(path, FOLDER_MODE)  # noqa: PTH101 - lstat checked it is a folder
    return path


def ensure(tree: Path) -> Path:
    """Make or check the brain folder and the history folder of ``tree``.
    Return the history folder. Raise ``BrainError``."""
    try:
        brain = _ensure_folder(tree, BRAIN_DIR)
        return _ensure_folder(brain, HISTORY_DIR.rsplit("/", 1)[1])
    except OSError as err:
        msg = f"cannot prepare the brain folder: {err.strerror or err}"
        raise BrainError(msg) from err


def history_root(tree: Path) -> Path:
    """The folder of the history in ``tree`` (not checked)."""
    return tree / HISTORY_DIR


# The parts of a snapshot path after the history folder: run, folder, file.
_SNAPSHOT_PARTS = 3


def file_limit(path: str) -> int:
    """The largest size of the brain file ``path`` (a tree path) that the
    commit reads: ``MAX_SNAPSHOT_BYTES`` for a conversation snapshot file
    (``.hagent/history/<run>/snapshots/<file>``) and for the step log of a
    run (``.hagent/history/<run>/step-log.jsonl``), else ``MAX_FILE_BYTES``
    (TASK-134, TASK-200)."""
    parts = path.split("/")
    history = HISTORY_DIR.split("/")
    if parts[: len(history)] != history:
        return MAX_FILE_BYTES
    # <run>/snapshots/<file> or <run>/step-log.jsonl
    rest = parts[len(history) :]
    snapshot = rest[1:2] == [SNAPSHOTS_DIR] and len(rest) == _SNAPSHOT_PARTS
    log = rest[1:] == [STEP_LOG_FILE]
    return MAX_SNAPSHOT_BYTES if snapshot or log else MAX_FILE_BYTES


@dataclass(frozen=True, slots=True)
class BrainFiles:
    """The result of ``files``: the brain files that the app read and that
    ``main`` does not hold with the same bytes, the brain files that the app
    read and that ``main`` holds with the same bytes, and the brain files
    that it skipped, with the reason."""

    found: dict[str, bytes] = field(default_factory=dict)
    same: set[str] = field(default_factory=set)
    skipped: list[tuple[str, str]] = field(default_factory=list)


def files(
    tree: Path,
    runs: Collection[str] | None = None,
    known: Mapping[str, str] | None = None,
) -> BrainFiles:
    """The brain files of ``tree``: tree path to bytes. It reads with the
    rules of design-code-first 5.4 and skips each refused entry. It runs in
    a thread. Raise ``BrainError`` when the folder is not a folder of the
    app, holds more than ``MAX_FILES`` files, or holds more than
    ``MAX_TOTAL_BYTES`` bytes: the caller then commits nothing, so no file
    leaves ``main`` that the app did not read.

    With ``runs``, it reads only the run folders of the history with these
    names. A name that is not a real folder is skipped.

    ``known`` maps a tree path to the git object ID of its regular file in
    ``main``. A file that the read finds with that object ID goes into
    ``same``, not into ``found``: the result does not keep its bytes
    (TASK-192). The bounds count each file that the read accepts, also the
    files in ``same``."""
    result = BrainFiles()
    found = result.found
    known = known or {}
    total = 0
    root = tree / BRAIN_DIR
    try:
        info = os.lstat(root)
    except FileNotFoundError:
        return result
    if not _good_folder(info):
        msg = f"{root} is not a brain folder of the app"
        raise BrainError(msg)
    for folder, names, entries in _walk(tree, runs):
        names.sort()
        for name in sorted(entries):
            path = Path(folder, name).relative_to(tree).as_posix()
            if is_temp(path):
                # A write in progress, or the rest of a stopped one: never a
                # brain file (TASK-148).
                continue
            # The file bound counts the files in same too (TASK-192).
            if len(found) + len(result.same) >= MAX_FILES:
                msg = f"the brain folder of {tree} holds more than {MAX_FILES} files"
                raise BrainError(msg)
            data = read_file(tree, path, file_limit(path), any_mode=True)
            if isinstance(data, Refusal):
                _LOG.warning("skipped the brain file %s: %s", path, data.reason)
                result.skipped.append((path, data.reason))
                continue
            total += len(data)
            if total > MAX_TOTAL_BYTES:
                msg = (
                    f"the brain folder of {tree} holds more than "
                    f"{MAX_TOTAL_BYTES} bytes"
                )
                raise BrainError(msg)
            sha = known.get(path)
            if sha is not None and blob_id(data, len(sha)) == sha:
                result.same.add(path)
                continue
            found[path] = data
    return result


def _walk(
    tree: Path, runs: Collection[str] | None
) -> Iterable[tuple[str, list[str], list[str]]]:
    """``os.walk`` of the brain folder, or of the run folders ``runs``."""
    if runs is None:
        yield from os.walk(tree / BRAIN_DIR, followlinks=False)
        return
    history = history_root(tree)
    for name in sorted(runs):
        folder = history / name
        if "/" in name or name in {"", ".", ".."}:
            continue
        try:
            info = os.lstat(folder)
        except OSError:
            continue
        if stat.S_ISDIR(info.st_mode):
            yield from os.walk(folder, followlinks=False)


@dataclass(frozen=True, slots=True)
class RunSize:
    """One run folder of the history: its start time, name, file count and
    byte count."""

    started: str
    name: str
    files: int
    size: int


def run_sizes(history: Path) -> list[RunSize]:
    """The run folders of ``history`` with a readable ``run.json``, oldest
    first. It runs in a thread."""
    found: list[RunSize] = []
    try:
        entries = list(os.scandir(history))
    except FileNotFoundError:
        return []
    for entry in entries:
        if not entry.is_dir(follow_symlinks=False):
            continue
        started = _started(Path(entry.path))
        if started is None:
            continue
        count = size = 0
        for folder, _names, names in os.walk(entry.path, followlinks=False):
            for name in names:
                with contextlib.suppress(OSError):
                    size += os.lstat(Path(folder, name)).st_size
                    count += 1
        found.append(RunSize(started, entry.name, count, size))
    found.sort(key=lambda r: (r.started, r.name))
    return found


def batches(runs: Iterable[RunSize]) -> list[list[str]]:
    """Split ``runs`` into groups, in order, so that each group stays within
    ``MAX_FILES`` files and ``MAX_TOTAL_BYTES`` bytes. A run above a bound
    is a group of its own (its commit then fails)."""
    groups: list[list[str]] = []
    group: list[str] = []
    count = size = 0
    for run in runs:
        if group and (
            count + run.files > MAX_FILES or size + run.size > MAX_TOTAL_BYTES
        ):
            groups.append(group)
            group, count, size = [], 0, 0
        group.append(run.name)
        count += run.files
        size += run.size
    if group:
        groups.append(group)
    return groups


def _started(folder: Path) -> str | None:
    try:
        data = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        return str(data.get("started_at", ""))
    except OSError, ValueError, AttributeError:
        return None


def missing(tree: Path, path: str) -> bool:
    """True if the tree has no entry at ``path`` (no symlink followed)."""
    try:
        os.lstat(tree / path)
    except FileNotFoundError:
        return True
    except NotADirectoryError:
        return True
    return False


def brain_bytes(tree: Path) -> int:
    """The bytes of all files of the brain folder of ``tree``, with no
    symlink followed. It runs in a thread."""
    total = 0
    for folder, _names, names in os.walk(tree / BRAIN_DIR, followlinks=False):
        for name in names:
            with contextlib.suppress(OSError):
                total += os.lstat(Path(folder, name)).st_size
    return total


def prune_plan(
    runs: Iterable[RunSize],
    total: int,
    *,
    keep: int | None = None,
    target: int | None = None,
    protect: Collection[str] = frozenset(),
) -> list[str]:
    """The names of the runs to remove, oldest first. ``runs`` are the run
    folders of the history (``run_sizes``) and ``total`` is the size of the
    whole brain folder (``brain_bytes``). Two rules:

    - The count rule: the runs past the newest ``keep`` (default
      ``MAX_TREE_RUNS``).
    - The size rule (TASK-130): the oldest runs until the brain folder holds
      at most ``target`` bytes (default ``TARGET_TOTAL_BYTES``).

    A run that ``protect`` names stays, and the newest run stays. The folder
    can then stay above ``target``: the commit tries it all the same."""
    keep = MAX_TREE_RUNS if keep is None else keep
    target = TARGET_TOTAL_BYTES if target is None else target
    ordered = sorted(runs, key=lambda r: (r.started, r.name))
    count = {r.name for r in ordered[: max(0, len(ordered) - keep)]}
    newest = ordered[-1].name if ordered else None
    removed: list[str] = []
    for run in ordered:
        if run.name in protect or run.name == newest:
            continue
        if run.name in count or total > target:
            removed.append(run.name)
            total -= run.size
    return removed


def run_files(tree: Path, names: Iterable[str]) -> dict[str, dict[str, int]]:
    """For each run folder ``names`` of the history of ``tree``: the tree
    path and the
    size of each entry that ``drop_run`` would remove, with no symlink
    followed. A symlink gets the size -1, so it never matches a blob of
    ``main``. A name that is not a real folder gets no entry. It runs in a
    thread."""
    history = history_root(tree)
    found: dict[str, dict[str, int]] = {}
    for name in names:
        if "/" in name or name in {"", ".", ".."}:
            continue
        folder = history / name
        try:
            if not stat.S_ISDIR(os.lstat(folder).st_mode):
                continue
        except OSError:
            continue
        sizes: dict[str, int] = {}
        for parent, dirs, entries in os.walk(folder, followlinks=False):
            for entry in [*entries, *dirs]:
                path = Path(parent, entry)
                try:
                    info = os.lstat(path)
                except OSError:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    continue
                size = -1 if stat.S_ISLNK(info.st_mode) else info.st_size
                sizes[path.relative_to(tree).as_posix()] = size
        found[name] = sizes
    return found


def lacking(local: Mapping[str, int], held: Mapping[str, int]) -> list[str]:
    """The paths of ``local`` (``run_files`` of one run) that ``main``
    lacks: ``held`` (the blob sizes of ``main``) has no blob at the path, or
    a blob of another size. A file that the commit skipped keeps the old
    bytes of ``main``, so the size tells it apart."""
    return sorted(p for p, size in local.items() if held.get(p) != size)


def drop_run(history: Path, name: str) -> bool:
    """Remove the run folder ``name`` of ``history``. Return True when it
    removed a folder. A name with a path part, or an entry that is not a
    real folder, stays. It runs in a thread."""
    if "/" in name or name in {"", ".", ".."}:
        return False
    folder = history / name
    try:
        info = os.lstat(folder)
    except OSError:
        return False
    if not stat.S_ISDIR(info.st_mode):
        return False
    shutil.rmtree(folder)
    return True


def drop_runs(history: Path, names: Iterable[str]) -> list[str]:
    """Remove the run folders ``names`` of ``history`` (``drop_run``).
    Return the removed names. It runs in a thread."""
    return [name for name in names if drop_run(history, name)]


def prune_runs(
    history: Path,
    keep: int | None = None,
    protect: frozenset[str] = frozenset(),
    target: int | None = None,
    total: int | None = None,
) -> list[str]:
    """Remove the oldest run folders of ``history`` with the rules of
    ``prune_plan``: the runs past the newest ``keep``, and the oldest runs
    until the brain folder holds at most ``target`` bytes. ``total`` is the
    size of the brain folder (``brain_bytes``); without it, the size of the
    runs. The age is the start time in ``run.json``. A run that ``protect``
    names stays (the run that the next turn continues from). Return the
    removed names. The caller commits each run to git first. It runs in a
    thread."""
    runs = run_sizes(history)
    if total is None:
        total = sum(r.size for r in runs)
    removed = prune_plan(runs, total, keep=keep, target=target, protect=protect)
    return drop_runs(history, removed)


def append_chat(tree: Path, entries: Iterable[Mapping[str, Any]]) -> int:
    """Append ``entries`` to the chat transcript of ``tree``. Return the count
    of the new lines. It runs in a thread. Raise ``TreeError``."""
    return _append_lines(tree, CHAT_FILE, entries)


def append_plan_archive(tree: Path, entries: Iterable[Mapping[str, Any]]) -> int:
    """Append ``entries`` to the plan archive of ``tree`` (TASK-170). Return
    the count of the new lines. It runs in a thread. Raise ``TreeError``.

    TASK-177: when the plan archive has ``PLAN_ARCHIVE_ROTATE_BYTES`` or
    more, it first moves to ``PLAN_ARCHIVE_ROTATED`` (the older rotated
    file goes), and the entries start a new plan archive. So each read
    stays far below ``MAX_FILE_BYTES``."""
    lines = list(entries)
    if lines:
        _rotate(tree, PLAN_ARCHIVE_FILE, PLAN_ARCHIVE_ROTATED)
    return _append_lines(tree, PLAN_ARCHIVE_FILE, lines)


def _rotate(tree: Path, path: str, rotated: str) -> None:
    """Move the brain file ``path`` to ``rotated`` when it has
    ``PLAN_ARCHIVE_ROTATE_BYTES`` or more. The folder belongs to the app,
    and ``os.replace`` follows no symlink."""
    try:
        info = os.lstat(tree / path)
    except FileNotFoundError:
        return
    if stat.S_ISREG(info.st_mode) and info.st_size >= PLAN_ARCHIVE_ROTATE_BYTES:
        (tree / path).replace(tree / rotated)
        _LOG.info("rotated the plan archive %s to %s", tree / path, rotated)


def read_plan_archive(tree: Path, agent_id: str) -> list[dict[str, Any]]:
    """The entries of the plan archive of ``tree``, oldest first: the
    rotated file, then the current file (TASK-177). A line that is not a
    JSON object is skipped. When a read fails or the rules refuse a file
    (for example a file above ``MAX_FILE_BYTES``), the app logs a warning
    with ``agent_id`` and skips that file. A missing file is no warning."""
    found: list[dict[str, Any]] = []
    for path in (PLAN_ARCHIVE_ROTATED, PLAN_ARCHIVE_FILE):
        try:
            data = read_file(tree, path, MAX_FILE_BYTES, any_mode=True)
        except OSError as err:
            _LOG.warning(
                "agent %s: the read of the plan archive %s failed: %s",
                agent_id,
                path,
                err,
            )
            continue
        if isinstance(data, Refusal):
            if data.reason != "missing":
                _LOG.warning(
                    "agent %s: the app refused the plan archive %s (%s)",
                    agent_id,
                    path,
                    data.reason,
                )
            continue
        found += _json_lines(data)
    return found


def _append_lines(tree: Path, path: str, entries: Iterable[Mapping[str, Any]]) -> int:
    """Append ``entries`` as JSON lines to the brain file ``path``."""
    lines = [json.dumps(dict(e), ensure_ascii=False, sort_keys=True) for e in entries]
    if not lines:
        return 0
    target = tree / path
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        info = None
    if info is not None and not stat.S_ISREG(info.st_mode):
        msg = f"{path} is not a regular file"
        raise TreeError(msg)
    text = "\n".join(lines) + "\n"
    # The folder belongs to the app (``ensure``), so a plain append is safe.
    fd = os.open(
        target,
        os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o644,
    )
    try:
        view = memoryview(text.encode("utf-8"))
        while view:
            view = view[os.write(fd, view) :]
    finally:
        os.close(fd)
    return len(lines)


def _read_lines(tree: Path, path: str) -> list[dict[str, Any]]:
    """The JSON object lines of the brain file ``path``, oldest first."""
    data = read_file(tree, path, MAX_FILE_BYTES, any_mode=True)
    if isinstance(data, Refusal):
        return []
    return _json_lines(data)


def _json_lines(data: bytes) -> list[dict[str, Any]]:
    """The JSON object lines of ``data``, in order."""
    found: list[dict[str, Any]] = []
    for line in data.decode("utf-8", "replace").splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            found.append(item)
    return found


def is_temp(path: str) -> bool:
    """True for the tree path of a temporary file of ``_write_json``: a file
    directly in the brain folder whose name matches ``TEMP_PATTERNS``."""
    folder, _, name = path.rpartition("/")
    return folder == BRAIN_DIR and any(
        fnmatch.fnmatchcase(name, pattern) for pattern in TEMP_PATTERNS
    )


# The write locks of the brain JSON files, by the absolute path of the file
# (TASK-148). The writes run in threads. One lock for each file serialises
# them, so that only a writer that holds the lock removes temporary files:
# never the live temporary file of another writer.
_WRITE_LOCKS: dict[str, threading.Lock] = {}
_WRITE_LOCKS_GUARD = threading.Lock()


def _write_lock(target: Path) -> threading.Lock:
    key = os.path.abspath(target)  # noqa: PTH100 - no symlink resolve
    with _WRITE_LOCKS_GUARD:
        lock = _WRITE_LOCKS.get(key)
        if lock is None:
            lock = _WRITE_LOCKS[key] = threading.Lock()
        return lock


def _drop_temps(tree: Path, pattern: str) -> None:
    """Remove the temporary files ``pattern`` that a stop of the app left in
    the brain folder (review N6). Only a writer that holds the write lock of
    the file calls it (TASK-148): a reader never removes a temporary file,
    because it can be the live file of a write in progress."""
    folder = tree / BRAIN_DIR
    if not folder.is_dir() or folder.is_symlink():
        return
    for temp in folder.glob(pattern):
        with contextlib.suppress(OSError):
            if stat.S_ISREG(os.lstat(temp).st_mode):
                temp.unlink()


def _read_json(tree: Path, path: str, limit: int) -> Any:
    """The JSON value of the brain file ``path``, or ``None`` when the file
    is missing, refused or bad."""
    data = read_file(tree, path, limit, any_mode=True)
    if isinstance(data, Refusal):
        return None
    try:
        return json.loads(data)
    except ValueError:
        return None


def _write_json(tree: Path, path: str, value: Any, temps: str) -> None:
    """Replace the brain file ``path`` with ``value`` as JSON. The write goes
    to a new file and then replaces the old one, so a stop of the app leaves
    the old or the new file. The folder belongs to the app (``ensure``).

    The write lock of the file serialises the writes (TASK-148). When the
    temporary file is gone before the rename, the write tries again with a
    new one, up to ``WRITE_TRIES`` tries. Raise ``TreeError``, or the
    ``OSError`` of the last try."""
    text = json.dumps(value, ensure_ascii=False, indent=1)
    target = tree / path
    with _write_lock(target):
        try:
            info = os.lstat(target)
        except FileNotFoundError:
            info = None
        if info is not None and not stat.S_ISREG(info.st_mode):
            msg = f"{path} is not a regular file"
            raise TreeError(msg)
        _drop_temps(tree, temps)
        for attempt in range(1, WRITE_TRIES + 1):
            try:
                _write_once(target, temps, text)
            except FileNotFoundError:
                if attempt == WRITE_TRIES:
                    raise
                _LOG.warning(
                    "the temporary file of %s was gone before the rename; try %d of %d",
                    path,
                    attempt + 1,
                    WRITE_TRIES,
                )
            else:
                return


def _write_once(target: Path, temps: str, text: str) -> None:
    """One try of ``_write_json``: write a new temporary file and rename it
    to ``target``."""
    temp = target.with_name(temps.replace("*", secrets.token_hex(4)))
    fd = os.open(
        temp,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o644,
    )
    try:
        view = memoryview((text + "\n").encode("utf-8"))
        while view:
            view = view[os.write(fd, view) :]
    finally:
        os.close(fd)
    try:
        temp.replace(target)
    except OSError:
        with contextlib.suppress(OSError):
            temp.unlink()
        raise


def read_plan(tree: Path) -> list[dict[str, Any]]:
    """The steps of the plan file of ``tree``. A missing, refused or bad
    file gives no steps. A step that is not a JSON object is skipped. It
    removes no temporary file (TASK-148)."""
    items = _read_json(tree, PLAN_FILE, MAX_PLAN_BYTES)
    if not isinstance(items, list):
        return []
    return [i for i in items if isinstance(i, dict)]


def write_plan(tree: Path, items: Iterable[Mapping[str, Any]]) -> None:
    """Replace the plan file of ``tree`` with ``items``. It runs in a
    thread. Raise ``TreeError``."""
    _write_json(tree, PLAN_FILE, [dict(i) for i in items], PLAN_TEMPS)


def read_goal(tree: Path) -> dict[str, Any] | None:
    """The goal file of ``tree`` as a JSON object, or ``None`` when it is
    missing, refused or bad. It runs in a thread. It removes no temporary
    file (TASK-148)."""
    data = _read_json(tree, GOAL_FILE, MAX_GOAL_BYTES)
    return data if isinstance(data, dict) else None


def goal_present(tree: Path) -> bool:
    """True when ``tree`` has an entry at the goal file path, readable or
    not. It runs in a thread."""
    try:
        os.lstat(tree / GOAL_FILE)
    except OSError:
        return False
    return True


def goal_fits(data: Mapping[str, Any]) -> bool:
    """True when ``data`` as a goal file is not over ``MAX_GOAL_BYTES``, so
    that ``read_goal`` can read it again."""
    text = json.dumps(dict(data), ensure_ascii=False, indent=1) + "\n"
    return len(text.encode("utf-8")) <= MAX_GOAL_BYTES


def write_goal(tree: Path, data: Mapping[str, Any]) -> None:
    """Replace the goal file of ``tree`` with ``data``. It runs in a thread.
    Raise ``TreeError``, also for data over ``MAX_GOAL_BYTES``: the next
    ``read_goal`` would refuse that file."""
    if not goal_fits(data):
        msg = f"{GOAL_FILE} would be over {MAX_GOAL_BYTES} bytes"
        raise TreeError(msg)
    _write_json(tree, GOAL_FILE, dict(data), GOAL_TEMPS)


def read_chat(tree: Path) -> list[dict[str, Any]]:
    """The entries of the chat transcript of ``tree``, oldest first. A line
    that is not a JSON object is skipped."""
    return _read_lines(tree, CHAT_FILE)


__all__ = [
    "BRAIN_DIR",
    "BRAIN_FAILED",
    "BRAIN_RUN_DROPPED",
    "BRAIN_TOPS",
    "CHAT_FILE",
    "HISTORY_DIR",
    "MAX_FILE_BYTES",
    "MAX_PARTIAL_RUNS",
    "MAX_SNAPSHOT_BYTES",
    "MAX_TOTAL_BYTES",
    "MAX_TREE_RUNS",
    "PLAN_ARCHIVE_FILE",
    "PLAN_ARCHIVE_ROTATED",
    "PLAN_ARCHIVE_ROTATE_BYTES",
    "PLAN_FILE",
    "TARGET_TOTAL_BYTES",
    "TEMP_PATTERNS",
    "WRITE_TRIES",
    "BrainError",
    "BrainFiles",
    "RunSize",
    "append_chat",
    "append_plan_archive",
    "batches",
    "brain_bytes",
    "drop_run",
    "drop_runs",
    "ensure",
    "file_limit",
    "files",
    "history_root",
    "is_brain_parts",
    "is_brain_path",
    "is_temp",
    "lacking",
    "missing",
    "prune_plan",
    "prune_runs",
    "read_chat",
    "read_plan",
    "read_plan_archive",
    "run_files",
    "run_sizes",
    "write_plan",
]
