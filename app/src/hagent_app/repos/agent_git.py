"""The git operations that the conversation of a code agent can reach
(design-code-first 5.3, 5.4 and 11.4, TASK-66.2 review N6).

The ``git.*`` tools of a turn call these functions. Each one builds the
argument list of git itself from typed values. No text of the agent reaches
git as an option:

- **Refs.** A ref matches ``REF_PATTERN``: a hexadecimal object name, or
  ``main`` or ``HEAD``, with ``~N`` and ``^`` steps. ``resolve`` turns it
  into a full commit SHA (``rev-parse --end-of-options``). Only the full SHA
  goes to the next command, so no value that starts with ``-`` reaches git.
- **Paths.** A path is a relative tree path (``tree_parts``). It goes to git
  after ``--`` with the ``:(literal)`` magic, so git reads no glob and no
  other pathspec magic.
- **Options.** The runner refuses the options of ``git.REFUSED_OPTIONS``
  before ``--`` (``Git.check_command``), so a later caller cannot add
  ``--output`` by mistake. Each diff gets ``--no-ext-diff``,
  ``--no-textconv`` and ``--no-color``.

**Vetted snapshot.** Git runs as the app (root) on a tree that the code of
the agent controls. ``git add`` would read hard links, FIFOs and embedded
repositories (a gitlink), and a check before ``git add`` leaves a race. So
no tool runs ``git add`` on the tree. ``snapshot`` reads each file with the
rules of design-code-first 5.4 (``repos/tree.read_file``: no symlink, a
regular file with one link, on the same file system, at most
``MAX_FILE_BYTES``). The commit and the diff of the working tree hold these
bytes only (``Git.commit_files`` and ``Git.tree_with``: ``hash-object
--no-filters`` and a temporary index). A refused file is not in the
snapshot: ``git.commit`` refuses the commit and names the file, and
``git.diff`` names it. The snapshot leaves out the brain files: the agent
cannot write them. ``commit`` adds the brain folder of the tree as the app
reads it (``RepoService.brain_for_main``, TASK-200), so each commit of the
agent carries the brain of that moment.

The caller holds the repository lock for each function, except ``commit``
and ``restore``: they take it themselves.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hagent_app.agents.store import record_code_commit
from hagent_app.repos.accepted import AcceptedView
from hagent_app.repos.brain import BrainError, is_brain_path, refuses_agent_write
from hagent_app.repos.git import BRANCH_REF, Git, GitError, Identity
from hagent_app.repos.tree import (
    Refusal,
    blob_id,
    read_code_file,
    read_file,
    read_link,
    write_file,
)

if TYPE_CHECKING:
    from hagent_app.agents.models import Agent
    from hagent_app.repos.service import RepoService

_LOG = logging.getLogger(__name__)

REF_PATTERN = re.compile(r"^(?:[0-9a-f]{4,64}|main|HEAD)(?:~[0-9]{1,4}|\^)*$")
# The largest file in a snapshot, as for the reload copy.
MAX_FILE_BYTES = 4 * 1024 * 1024
# The most characters of git output that a tool returns.
MAX_OUTPUT_CHARS = 6_000
MAX_LOG = 50
MAX_MESSAGE_CHARS = 4_000
MAX_PATHS = 100
_GITLINK = "160000"
_SYMLINK = "120000"
_EXECUTABLE = "100755"
# The folder of the state files (design-code-first 9.6). A restore of an
# existing state file needs its expected hash.
STATE_FOLDER = "state"


class AgentGitError(GitError):
    """A refused or failed git operation of the agent. ``code`` is stable."""


def tree_parts(path: str) -> list[str] | None:
    """The parts of a relative tree path, or ``None``.

    A leading ``/repo/`` is accepted. An absolute path elsewhere, a ``..``
    part, an empty part and a part that starts with ``-`` are not.
    """
    text = path.strip()
    if text.startswith("/repo/"):
        text = text[len("/repo/") :]
    elif text.startswith("/"):
        return None
    text = text.rstrip("/")
    if not text or text == ".":
        return []
    parts = [p for p in text.split("/") if p not in {"", "."}]
    if any(p == ".." or p.startswith("-") or "\0" in p for p in parts):
        return None
    return parts


def check_paths(paths: Sequence[str]) -> list[str]:
    """The normalised tree paths of ``paths``. Raise ``AgentGitError``."""
    if len(paths) > MAX_PATHS:
        msg = f"at most {MAX_PATHS} paths"
        raise AgentGitError(msg, "invalid_path")
    found: list[str] = []
    for path in paths:
        parts = tree_parts(path)
        if parts is None:
            msg = f"the path {path[:200]!r} is not a path of the working tree"
            raise AgentGitError(msg, "out_of_scope")
        found.append("/".join(parts))
    return found


def pathspecs(paths: Sequence[str]) -> list[str]:
    """The literal pathspecs of ``paths``, after ``--``. An empty path means
    the whole tree."""
    if not paths or any(not p for p in paths):
        return []
    return ["--", *(f":(literal){p}" for p in paths)]


async def resolve(git: Git, ref: str) -> str:
    """The full commit SHA of ``ref``. Raise ``AgentGitError``."""
    if not REF_PATTERN.fullmatch(ref):
        msg = f"{ref[:100]!r} is not a commit name: use a SHA, main or HEAD"
        raise AgentGitError(msg, "invalid_ref")
    name = BRANCH_REF + ref[len("main") :] if ref.startswith("main") else ref
    try:
        out = await git.text(
            "rev-parse", "--verify", "--quiet", "--end-of-options", name + "^{commit}"
        )
    except GitError as err:
        msg = f"no commit {ref[:100]!r}"
        raise AgentGitError(msg, "not_found") from err
    sha = out.strip()
    if not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        msg = f"no commit {ref[:100]!r}"
        raise AgentGitError(msg, "not_found")
    return sha


def cut(text: str, limit: int = MAX_OUTPUT_CHARS) -> tuple[str, bool]:
    """``text`` cut to ``limit`` characters, and True when it was cut."""
    if len(text) <= limit:
        return text, False
    return text[:limit], True


@dataclass(slots=True)
class Snapshot:
    """The vetted state of the working tree against ``main``.

    ``files`` holds the bytes of each new or changed file, ``removed`` each
    path of ``main`` that the tree no longer has, and ``refused`` each file
    that the rules of design-code-first 5.4 refused, with the reason.
    ``executable`` holds each path of ``files`` whose owner can run it in
    the tree (mode 100755), and ``main_executable`` each file of ``main``
    with the mode 100755 (TASK-205).
    """

    head: str
    files: dict[str, bytes] = field(default_factory=dict)
    removed: list[str] = field(default_factory=list)
    refused: list[tuple[str, str]] = field(default_factory=list)
    executable: set[str] = field(default_factory=set)
    main_executable: set[str] = field(default_factory=set)

    @property
    def changed(self) -> bool:
        """True when the tree differs from ``main``."""
        return bool(self.files or self.removed)


async def _entries(git: Git, spec: list[str]) -> dict[str, tuple[str, str]]:
    """The entries of ``main``: path to mode and object ID."""
    out = await git.run("ls-tree", "-r", "-z", "--full-tree", BRANCH_REF, *spec)
    found: dict[str, tuple[str, str]] = {}
    for record in out.split(b"\0"):
        if not record:
            continue
        meta, _, name = record.partition(b"\t")
        mode, _kind, sha = meta.decode().split(" ")
        found[name.decode("utf-8", "surrogateescape")] = (mode, sha)
    return found


def _decode(raw: bytes) -> str | None:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


async def snapshot(  # noqa: PLR0912 - one branch for each kind of entry
    git: Git, tree: Path, paths: Sequence[str] = ()
) -> Snapshot:
    """The vetted snapshot of ``paths`` (all of the tree when empty).

    It lists the files of ``main`` and the untracked, not ignored files of
    the tree, and reads each one with the rules of design-code-first 5.4.
    The caller holds the repository lock.
    """
    head = await git.head()
    if head is None:
        msg = "main has no commit"
        raise AgentGitError(msg, "git_failed")
    spec = pathspecs(paths)
    entries = await _entries(git, spec)
    out = await git.run("ls-files", "-z", "--others", "--exclude-standard", *spec)
    untracked = [n for n in out.split(b"\0") if n]
    snap = Snapshot(head)
    names: set[str] = set()
    for path, (mode, _sha) in entries.items():
        if mode == _EXECUTABLE:
            snap.main_executable.add(path)
        if mode == _GITLINK:
            # An embedded repository in main: the commit drops it.
            snap.removed.append(path)
            continue
        names.add(path)
    for raw in untracked:
        name = _decode(raw)
        if name is None:
            snap.refused.append((raw.decode("utf-8", "replace")[:200], "path"))
        elif name.endswith("/"):
            # ls-files names an embedded repository as a folder.
            snap.refused.append((name, "embedded_repository"))
        else:
            names.add(name)
    for path in sorted(names):
        # The app reads the brain folder itself (``commit``, TASK-200): the
        # snapshot of the agent never holds it.
        if is_brain_path(path):
            continue
        read = await asyncio.to_thread(read_code_file, tree, path, MAX_FILE_BYTES)
        entry = entries.get(path)
        if isinstance(read, Refusal):
            if read.reason == "missing":
                if entry is not None:
                    snap.removed.append(path)
            elif (
                entry is not None
                and entry[0] == _SYMLINK
                and read.reason == "symlink"
                and await _same_link(tree, path, entry[1])
            ):
                # A symlink of main with the same target: no change. The
                # app commits no symlink, so a new target is refused.
                continue
            else:
                snap.refused.append((path, read.reason))
            continue
        data, executable = read
        if (
            entry is not None
            and entry[0] != _SYMLINK
            and blob_id(data, len(entry[1])) == entry[1]
            and executable == (entry[0] == _EXECUTABLE)
        ):
            continue
        snap.files[path] = data
        if executable:
            snap.executable.add(path)
    return snap


async def _same_link(tree: Path, path: str, sha: str) -> bool:
    """True when the symlink ``path`` of the tree has the target that the
    blob ``sha`` of ``main`` holds (git stores a symlink as a blob of its
    target)."""
    target = await asyncio.to_thread(read_link, tree, path)
    return not isinstance(target, Refusal) and blob_id(target, len(sha)) == sha


@dataclass(frozen=True, slots=True)
class Commit:
    """The outcome of ``commit``: the new SHA (``None``: nothing to commit),
    and the counts of the written and removed files."""

    sha: str | None
    files: int
    removed: int


def author_of(agent: Agent) -> Identity:
    """The commit author of the agent (design-code-first 5.3)."""
    return Identity(agent.id, f"{agent.id}@hagent.invalid")


async def commit(
    repos: RepoService, agent: Agent, message: str, paths: Sequence[str] = ()
) -> Commit:
    """Commit the changes of ``paths`` (all when empty) with the agent as
    the author. Raise ``AgentGitError``.

    The sync runs first, with the current definition. A protected file
    that it writes back (event ``protected_file_restored``) refuses the
    commit (``protected_file``). A new rendering of an operator change is
    no refusal. The sync takes the repository lock itself, so it runs
    before this function takes it. A new commit sets the code commit time
    and SHA of the agent (``store.record_code_commit``).
    """
    text = message.strip()
    if not text:
        msg = "the commit message is empty"
        raise AgentGitError(msg, "invalid_arguments")
    if len(text) > MAX_MESSAGE_CHARS:
        msg = f"the commit message has more than {MAX_MESSAGE_CHARS} characters"
        raise AgentGitError(msg, "invalid_arguments")
    # The sync reads the current definition (the agent snapshot of the
    # turn can be old), writes each changed protected file back, records
    # the event and commits a new rendering of the operator.
    report = await repos.sync(agent.id)
    if report is None:
        msg = "the agent is not a code agent any more"
        raise AgentGitError(msg, "unavailable")
    if report.restored:
        names = ", ".join(item.path for item in report.restored)
        msg = (
            f"the protected files {names} differ from the approved content. "
            "The app wrote the approved content back. Only the operator "
            "changes them. Commit again."
        )
        raise AgentGitError(msg, "protected_file")
    git = repos.git(agent.id)
    tree = repos.paths(agent.id).tree
    async with repos.lock(agent.id):
        await git.require_main()
        snap = await snapshot(git, tree, paths)
        if snap.refused:
            shown = ", ".join(f"{p} ({r})" for p, r in snap.refused[:20])
            msg = (
                "the commit holds files that the app does not read (a symlink, "
                "a hard link, a file that is not regular, a file above "
                f"{MAX_FILE_BYTES // (1024 * 1024)} MiB or an embedded "
                f"repository): {shown}. Remove them, or add them to .gitignore. For a "
                "symlink of main: restore its old target or remove it."
            )
            raise AgentGitError(msg, "refused_files")
        try:
            view = await repos.accepted_view(agent.id)
        except OSError as err:
            msg = f"the guard cannot run, so the commit waits: {err}"
            raise AgentGitError(msg, "guard") from err
        if view is not None:
            await _with_accepted(git, snap, view)
        if not snap.changed:
            return Commit(None, 0, 0)
        files, removed = await _with_brain(repos, agent.id, git, snap, text)
        sha = await git.commit_files(
            author_of(agent),
            text,
            files,
            removed=removed,
            reset_index=True,
            executable=snap.executable,
        )
    # The agents list shows the time of this commit as its change time
    # (TASK-85). The commits of the app and of the operator do not come here.
    if sha is not None:
        agent_id, new = agent.id, sha
        await repos.database.run(lambda conn: record_code_commit(conn, agent_id, new))
    return Commit(sha, len(snap.files), len(snap.removed))


async def _with_brain(
    repos: RepoService, agent_id: str, git: Git, snap: Snapshot, message: str
) -> tuple[dict[str, bytes], list[str]]:
    """The files and the removed paths of a commit of the agent: the
    changes of ``snap`` and the brain folder of the tree (TASK-200). When
    the app cannot read the brain folder (``BrainError``: a bound), the
    commit holds the changes of the agent only, and the app records
    ``brain_commit_failed``. The brain branch still holds the brain. The
    caller holds the repository lock."""
    files = dict(snap.files)
    removed = list(snap.removed)
    try:
        found, gone = await repos.brain_for_main(agent_id, git)
    except BrainError as err:
        _LOG.warning(
            "code agent %s: the commit leaves out the brain folder: %s", agent_id, err
        )
        await repos.brain_failed(agent_id, message, err)
        return files, removed
    return files | found, removed + gone


async def _with_accepted(git: Git, snap: Snapshot, view: AcceptedView) -> None:
    """Put the accepted bytes in place of each guarded path of ``snap``
    (TASK-109). A commit then holds only bytes that the judge or the app
    accepted, also when the tree changed after the last diff check. The
    mode follows the tree: the guard checks bytes only (TASK-205). The
    caller holds the repository lock."""
    for path in [p for p in snap.files if view.guarded(p)]:
        new = view.files.get(path)
        old = await git.blob(path)
        del snap.files[path]
        if new is None:
            snap.executable.discard(path)
            if old is not None and path not in snap.removed:
                snap.removed.append(path)
        elif new != old or (path in snap.executable) != (path in snap.main_executable):
            snap.files[path] = new
    for path in [p for p in snap.removed if view.guarded(p)]:
        new = view.files.get(path)
        if new is not None:
            snap.removed.remove(path)
            if new != await git.blob(path):
                snap.files[path] = new
                if path in snap.main_executable:
                    snap.executable.add(path)


async def diff(  # noqa: PLR0913 - keyword-only options
    git: Git,
    tree: Path,
    *,
    base: str,
    target: str | None,
    paths: Sequence[str],
    stat: bool,
) -> dict[str, Any]:
    """The diff of ``base`` against ``target`` (a commit), or against the
    vetted snapshot of the working tree when ``target`` is ``None``. The
    caller holds the repository lock."""
    base_sha = await resolve(git, base)
    refused: list[tuple[str, str]] = []
    if target is None:
        snap = await snapshot(git, tree, paths)
        refused = snap.refused
        target_id = await git.tree_with(snap.files, snap.removed, snap.executable)
    else:
        target_id = await resolve(git, target)
    args = ["diff", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames"]
    if stat:
        args.append("--stat")
    out = await git.text(*args, base_sha, target_id, *pathspecs(paths))
    text, was_cut = cut(out)
    data: dict[str, Any] = {"diff": text, "cut": was_cut}
    if refused:
        data["refused"] = [{"path": p, "reason": r} for p, r in refused[:20]]
    return data


async def log(
    git: Git, *, ref: str, paths: Sequence[str], count: int
) -> list[dict[str, str]]:
    """The newest ``count`` commits of ``ref`` (at most ``MAX_LOG``)."""
    sha = await resolve(git, ref)
    out = await git.text(
        "log",
        "--no-color",
        f"--max-count={max(1, min(count, MAX_LOG))}",
        "--format=%H%x1f%an%x1f%aI%x1f%s%x1e",
        sha,
        *pathspecs(paths),
    )
    rows: list[dict[str, str]] = []
    for record in out.split("\x1e"):
        fields = record.strip().split("\x1f")
        if len(fields) == 4:  # noqa: PLR2004 - the fields of the format
            rows.append(
                {
                    "sha": fields[0],
                    "author": fields[1],
                    "date": fields[2],
                    "subject": fields[3][:200],
                }
            )
    return rows


async def show(git: Git, *, ref: str, path: str | None, patch: bool) -> dict[str, Any]:
    """One commit (with ``--stat``, and the patch with ``patch``), or the
    content of ``path`` at the commit."""
    sha = await resolve(git, ref)
    if path is not None:
        if not path:
            msg = "the path is empty"
            raise AgentGitError(msg, "invalid_path")
        try:
            data = await git.run("cat-file", "blob", f"{sha}:{path}")
        except GitError as err:
            msg = f"the commit {sha[:12]} has no file {path[:200]!r}"
            raise AgentGitError(msg, "not_found") from err
        if b"\0" in data[:8000]:
            return {"commit": sha, "path": path, "binary": True, "bytes": len(data)}
        text, was_cut = cut(data.decode("utf-8", "replace"))
        return {"commit": sha, "path": path, "content": text, "cut": was_cut}
    args = [
        "show",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--no-renames",
        "--format=commit %H%nAuthor: %an%nDate: %aI%n%n%B",
        "--stat",
    ]
    if patch:
        args.append("--patch")
    out = await git.text(*args, sha)
    text, was_cut = cut(out)
    return {"commit": sha, "show": text, "cut": was_cut}


# Checks that a write of ``data_bytes`` bytes at ``parts`` fits in the tree,
# and returns the code and the text of a limit, or ``None``.
type RoomCheck = Callable[[list[str], int], Awaitable[tuple[str, str] | None]]


def content_hash(data: bytes) -> str:
    """The hash of a file as the tree tools report it: the first 12 hex
    characters of the SHA-256 of its bytes (the ``bytes_hash`` rule of the
    Pydantic AI Harness file tools). A hash from ``tree.read_file`` or
    ``tree.file_info`` thus works as an expected hash."""
    return hashlib.sha256(data).hexdigest()[:12]


def shown(name: str) -> str:
    """A tree name for the model: a byte that is not UTF-8 becomes U+FFFD."""
    return name.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def is_state(name: str) -> bool:
    """True for a file below ``state/``."""
    return name.startswith(f"{STATE_FOLDER}/")


async def _check_state(
    tree: Path, name: str, data: bytes, expected: Mapping[str, str]
) -> None:
    """Refuse the restore of an existing state file without its current
    hash. The live function can write the file at any time, so a restore
    without the check could overwrite a newer value (design-code-first
    9.6). A file that already holds ``data`` needs no hash: the write
    changes nothing."""
    current = await asyncio.to_thread(
        read_file, tree, name, MAX_FILE_BYTES, any_mode=True
    )
    if isinstance(current, Refusal):
        if current.reason == "missing":
            return
        msg = (
            f"the state file {shown(name)!r} exists but cannot be read "
            f"({current.reason}), so its hash cannot be checked"
        )
        raise AgentGitError(msg, "expected_hash_required")
    if current == data:
        return
    want = expected.get(name)
    if want is None:
        msg = (
            f"{shown(name)!r} is a state file that the code of the agent "
            "can change. Read it first, and pass its hash in expected_hashes."
        )
        raise AgentGitError(msg, "expected_hash_required")
    if want != content_hash(current):
        msg = (
            f"the state file {shown(name)!r} changed (expected hash {want[:20]}, "
            f"current hash {content_hash(current)}). Read it again."
        )
        raise AgentGitError(msg, "conflict")


async def _check_states(
    git: Git,
    tree: Path,
    entries: Sequence[tuple[str, str, str]],
    expected: Mapping[str, str],
) -> None:
    """``_check_state`` for each state file of the entries of ``ls-tree``."""
    for name, mode, blob in entries:
        if is_state(name) and mode not in {_SYMLINK, _GITLINK}:
            data = await git.run("cat-file", "blob", blob)
            await _check_state(tree, name, data, expected)


async def restore(  # noqa: PLR0913 - one argument for each part of the restore
    repos: RepoService,
    agent: Agent,
    *,
    ref: str,
    paths: Sequence[str],
    owner: int | None,
    room: RoomCheck | None = None,
    expected_hashes: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Write the files of ``paths`` at the commit ``ref`` into the working
    tree, as the outer UID ``owner``. A folder restores each file below it.
    A brain path is refused. A symlink or an embedded repository of the
    commit is skipped. An existing file below ``state/`` needs its current
    hash in ``expected_hashes`` (``content_hash``). Raise ``AgentGitError``."""
    if not paths or any(not p for p in paths):
        msg = "name the files or folders to restore"
        raise AgentGitError(msg, "invalid_path")
    for path in paths:
        if refuses_agent_write(path):
            msg = (
                f"{path} is a file of the conversation history; only the app writes it"
            )
            raise AgentGitError(msg, "protected_file")
    git = repos.git(agent.id)
    tree = repos.paths(agent.id).tree
    written: list[str] = []
    skipped: list[dict[str, str]] = []
    async with repos.lock(agent.id):
        sha = await resolve(git, ref)
        out = await git.run(
            "ls-tree", "-r", "-z", "--full-tree", sha, *pathspecs(paths)
        )
        entries: list[tuple[str, str, str]] = []
        for record in out.split(b"\0"):
            if not record:
                continue
            meta, _, raw_name = record.partition(b"\t")
            mode, _kind, blob = meta.decode().split(" ")
            # surrogateescape keeps each byte of a name that is not UTF-8,
            # so the file restores under its own name (as in ``_entries``).
            entries.append((raw_name.decode("utf-8", "surrogateescape"), mode, blob))
        if not entries:
            msg = f"the commit {sha[:12]} has none of these paths"
            raise AgentGitError(msg, "not_found")
        # Each state check passes before the first write.
        await _check_states(git, tree, entries, expected_hashes or {})
        for name, mode, blob in entries:
            if is_brain_path(name):
                continue
            if mode in {_SYMLINK, _GITLINK}:
                skipped.append(
                    {
                        "path": shown(name),
                        "reason": "symlink"
                        if mode == _SYMLINK
                        else "embedded_repository",
                    }
                )
                continue
            data = await git.run("cat-file", "blob", blob)
            if room is not None:
                error = await room(name.split("/"), len(data))
                if error is not None:
                    raise AgentGitError(error[1], error[0])
            # The file keeps the executable bit of the commit (TASK-216), so
            # a later commit keeps the mode 100755.
            await asyncio.to_thread(
                write_file, tree, name, data, owner, executable=mode == _EXECUTABLE
            )
            written.append(shown(name))
    return {
        "commit": sha,
        "restored": written[:200],
        "count": len(written),
        "skipped": skipped[:50],
    }
