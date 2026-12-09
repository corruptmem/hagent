"""The read-only viewer of the repository of a code agent (TASK-66.13.1).

The operator reads the working tree and the history of a code agent through
these functions. Nothing here writes to the working tree, and nothing here
changes a ref.

The code of the agent controls the working tree, and the app reads it as
root. So each read follows the rules of ``repos/tree.py``:

- A **tree path** is a relative path of the working tree. ``check_path``
  refuses an absolute path, a ``..`` part, an empty part, a NUL byte and
  each ``.git`` part (in any case).
- Each read opens the folders one by one from the tree root with
  ``O_NOFOLLOW``. It never reads through a symlink. A symlink shows as an
  entry with its target text. ``link_target`` resolves the target as text
  against the tree (no system call), and a target out of the tree is
  refused.
- A file read accepts a regular file with one link on the file system of
  the tree, up to ``MAX_FILE_BYTES``.

Git runs only through the hardened runner (``repos/git.py``), never with a
pager, an external diff or a textconv driver. The uncommitted changes come
from the vetted snapshot of ``agent_git.snapshot``: git never reads a file
of the tree for them.
"""

from __future__ import annotations

import contextlib
import os
import stat
from pathlib import Path
from typing import Any

from hagent_app.repos.agent_git import AgentGitError, Snapshot, resolve, snapshot
from hagent_app.repos.git import Git, GitError

# The largest file that the viewer shows.
MAX_FILE_BYTES = 1024 * 1024
# The most bytes of a diff that a response holds.
MAX_DIFF_BYTES = 512 * 1024
# The most characters of one commit message.
MAX_MESSAGE_CHARS = 10_000
# The most bytes of git output for one page of the log. A larger page ends
# early, with ``truncated``.
MAX_LOG_BYTES = 4 * 1024 * 1024
# The most changed files that the changes view diffs. Above it the view
# gives the names only, with ``too_many_files``.
MAX_CHANGED_FILES = 200
# The most names that the changes view lists.
MAX_CHANGED_NAMES = 2000
# The most characters of a tree path.
MAX_PATH_CHARS = 4096
# The most entries of one folder that a listing reads.
MAX_FOLDER_ENTRIES = 10_000
# The most entries that a listing counts below one sub-folder.
MAX_CHILD_COUNT = 1000
DEFAULT_PAGE = 200
MAX_PAGE = 1000
DEFAULT_LOG = 50
MAX_LOG = 200
# The bytes at the start of a file that the binary check reads.
_BINARY_PROBE = 8000
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_TEMP_PREFIX = ".hagent-tmp-"
_DIFF_OPTIONS = ("--no-ext-diff", "--no-textconv", "--no-color", "--no-renames")
_LOG_FIELDS = 5
_SHOW_FIELDS = 6


class ViewerError(RuntimeError):
    """A refused or failed read. ``code`` is stable; ``status`` is HTTP."""

    def __init__(
        self, status: int, code: str, message: str, details: Any = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.details = details


def _invalid(text: str, why: str) -> ViewerError:
    return ViewerError(400, "invalid_path", f"{text[:200]!r} {why}")


def check_path(text: str, *, root: bool = False) -> list[str]:
    """The parts of the tree path ``text``. Raise ``ViewerError`` 400.

    ``root`` accepts the empty path (the tree root).
    """
    if len(text) > MAX_PATH_CHARS:
        msg = f"a path has at most {MAX_PATH_CHARS} characters"
        raise ViewerError(400, "invalid_path", msg)
    if "\0" in text:
        raise _invalid(text, "holds a NUL byte")
    if text == "":
        if root:
            return []
        raise _invalid(text, "is empty")
    if text.startswith("/"):
        raise _invalid(text, "is absolute: give a path in the working tree")
    parts = text.split("/")
    if any(p in {"", ".", ".."} for p in parts):
        raise _invalid(text, "has an empty, '.' or '..' part")
    if any(p.lower() == ".git" for p in parts):
        raise _invalid(text, "is in .git, which the viewer does not show")
    return parts


def link_target(parts: list[str], target: str) -> str | None:
    """The tree path that the symlink at ``parts`` points to, or ``None``
    when the target is out of the tree or in ``.git``.

    It resolves ``target`` as text against the folder of the link. It makes
    no system call, so it never looks at a path outside the tree. The tree
    root gives ``""``.
    """
    if not target or target.startswith("/") or "\0" in target:
        return None
    stack = list(parts[:-1])
    for part in target.split("/"):
        if part in {"", "."}:
            continue
        if part == "..":
            if not stack:
                return None
            stack.pop()
            continue
        if part.lower() == ".git":
            return None
        stack.append(part)
    return "/".join(stack)


def _shown(name: str) -> str | None:
    """``name`` as UTF-8 text, or ``None`` for a name that is not UTF-8."""
    try:
        return name.encode("utf-8", "surrogateescape").decode("utf-8")
    except UnicodeDecodeError:
        return None


def _readlink(dir_fd: int, name: str) -> str:
    return os.readlink(name, dir_fd=dir_fd)[:MAX_PATH_CHARS]


def _symlink_error(parts: list[str], target: str, *, last: bool) -> ViewerError:
    path = "/".join(parts)
    inside = link_target(parts, target)
    if inside is None:
        return ViewerError(
            403,
            "outside_tree",
            f"{path[:200]!r} is a symlink out of the working tree",
            {"path": path},
        )
    where = "is" if last else "passes through"
    return ViewerError(
        409,
        "symlink",
        f"{path[:200]!r} {where} a symlink; the viewer does not follow it",
        {"path": path, "target": inside},
    )


def _missing(parts: list[str]) -> ViewerError:
    path = "/".join(parts)
    return ViewerError(404, "not_found", f"no entry {path[:200]!r} in the tree")


def _open_dirs(tree: Path, parts: list[str]) -> list[int]:
    """The open folder of each part, from the tree root. The caller closes
    each descriptor. Raise ``ViewerError`` for a missing folder, a symlink
    or an entry that is not a folder."""
    try:
        fds = [os.open(tree, _DIR_FLAGS)]
    except FileNotFoundError as err:
        raise ViewerError(404, "no_repository", "the tree does not exist") from err
    try:
        for index, name in enumerate(parts):
            try:
                fds.append(os.open(name, _DIR_FLAGS, dir_fd=fds[-1]))
            except OSError as err:
                here = parts[: index + 1]
                raise _refused_dir(fds[-1], name, here) from err
    except BaseException:
        for fd in reversed(fds):
            os.close(fd)
        raise
    return fds


def _refused_dir(dir_fd: int, name: str, here: list[str]) -> ViewerError:
    try:
        info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return _missing(here)
    except OSError:
        return ViewerError(409, "not_a_folder", f"{'/'.join(here)!r} is not a folder")
    if stat.S_ISLNK(info.st_mode):
        return _symlink_error(here, _readlink(dir_fd, name), last=False)
    return ViewerError(409, "not_a_folder", f"{'/'.join(here)!r} is not a folder")


def _kind(mode: int) -> str:
    if stat.S_ISREG(mode):
        return "file"
    if stat.S_ISDIR(mode):
        return "dir"
    if stat.S_ISLNK(mode):
        return "symlink"
    return "other"


def _hidden(name: str) -> bool:
    return name.lower() == ".git" or name.startswith(_TEMP_PREFIX)


def _child_count(dir_fd: int, name: str) -> int:
    """The entries of the sub-folder ``name``, at most ``MAX_CHILD_COUNT``."""
    try:
        fd = os.open(name, _DIR_FLAGS, dir_fd=dir_fd)
    except OSError:
        return 0
    try:
        count = 0
        with os.scandir(fd) as it:
            for entry in it:
                if _hidden(entry.name):
                    continue
                count += 1
                if count >= MAX_CHILD_COUNT:
                    break
        return count
    finally:
        os.close(fd)


def _entry(fd: int, entry: os.DirEntry[str], prefix: list[str]) -> dict[str, Any]:
    info = entry.stat(follow_symlinks=False)
    kind = _kind(info.st_mode)
    name = _shown(entry.name)
    shown = (
        name
        if name is not None
        else entry.name.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    )
    parts = [*prefix, entry.name]
    item: dict[str, Any] = {
        "name": shown,
        # A name that is not UTF-8 cannot come back in a request.
        "path": "/".join([*prefix, name]) if name is not None else None,
        "kind": kind,
        "size": info.st_size if kind == "file" else 0,
    }
    if kind == "dir":
        item["entries"] = _child_count(fd, entry.name)
    elif kind == "symlink":
        target = _readlink(fd, entry.name)
        item["target"] = link_target(parts, target)
        item["outside"] = item["target"] is None
    elif kind == "file":
        item["links"] = info.st_nlink
    return item


def list_folder(
    tree: Path, path: str, *, offset: int = 0, limit: int = DEFAULT_PAGE
) -> dict[str, Any]:
    """One page of the folder ``path`` of the tree: folders first, then the
    other entries, each group by name (no case). ``.git`` is not listed."""
    parts = check_path(path, root=True)
    fds = _open_dirs(tree, parts)
    try:
        fd = fds[-1]
        entries: list[dict[str, Any]] = []
        truncated = False
        with os.scandir(fd) as it:
            for entry in it:
                if _hidden(entry.name):
                    continue
                if len(entries) >= MAX_FOLDER_ENTRIES:
                    truncated = True
                    break
                with contextlib.suppress(FileNotFoundError):
                    entries.append(_entry(fd, entry, parts))
    finally:
        for item in reversed(fds):
            os.close(item)
    entries.sort(key=lambda e: (e["kind"] != "dir", e["name"].casefold(), e["name"]))
    page = entries[offset : offset + limit]
    more = offset + limit < len(entries)
    return {
        "path": path,
        "entries": page,
        "count": len(entries),
        "offset": offset,
        "limit": limit,
        "truncated": more,
        "next_offset": offset + limit if more else None,
        "listing_truncated": truncated,
    }


def _binary(data: bytes) -> bool:
    if b"\0" in data[:_BINARY_PROBE]:
        return True
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def _read_fd(fd: int, root_dev: int, path: str) -> dict[str, Any]:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        raise _refused_file(path, "not_a_file")
    if info.st_nlink != 1:
        raise _refused_file(path, "hard_link")
    if info.st_dev != root_dev:
        raise _refused_file(path, "other_device")
    if info.st_size > MAX_FILE_BYTES:
        return {"path": path, "kind": "file", "size": info.st_size, "too_large": True}
    data = b""
    while len(data) <= MAX_FILE_BYTES:
        chunk = os.read(fd, MAX_FILE_BYTES + 1 - len(data))
        if not chunk:
            break
        data += chunk
    if len(data) > MAX_FILE_BYTES:
        return {"path": path, "kind": "file", "size": len(data), "too_large": True}
    result: dict[str, Any] = {"path": path, "kind": "file", "size": len(data)}
    if _binary(data):
        result["binary"] = True
    else:
        result["content"] = data.decode("utf-8")
    return result


def _refused_file(path: str, reason: str) -> ViewerError:
    return ViewerError(
        409,
        "refused_file",
        f"the viewer does not read {path[:200]!r} ({reason})",
        {"path": path, "reason": reason},
    )


def read_file(tree: Path, path: str) -> dict[str, Any]:
    """One entry of the tree: a file with its text (or the binary mark, or
    the too-large mark), or a symlink in the tree with its target. Raise
    ``ViewerError``."""
    parts = check_path(path)
    fds = _open_dirs(tree, parts[:-1])
    try:
        root_dev = os.fstat(fds[0]).st_dev
        dir_fd = fds[-1]
        name = parts[-1]
        try:
            info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        except FileNotFoundError as err:
            raise _missing(parts) from err
        if stat.S_ISLNK(info.st_mode):
            target = link_target(parts, _readlink(dir_fd, name))
            if target is None:
                raise ViewerError(
                    403,
                    "outside_tree",
                    f"{path[:200]!r} is a symlink out of the working tree",
                    {"path": path},
                )
            return {"path": path, "kind": "symlink", "target": target}
        if stat.S_ISDIR(info.st_mode):
            msg = f"{path[:200]!r} is a folder"
            raise ViewerError(409, "not_a_file", msg)
        if not stat.S_ISREG(info.st_mode):
            # No open of a FIFO, socket or device: an open of a device as
            # root can have side effects. ``_read_fd`` checks again after
            # the open, against a swap between the two calls.
            raise _refused_file(path, "not_a_file")
        try:
            fd = os.open(name, _FILE_FLAGS, dir_fd=dir_fd)
        except FileNotFoundError as err:
            raise _missing(parts) from err
        except OSError as err:
            raise _refused_file(path, "not_a_file") from err
        try:
            return _read_fd(fd, root_dev, path)
        finally:
            os.close(fd)
    finally:
        for fd in reversed(fds):
            os.close(fd)


# ------------------------------------------------------------- git reads


def git_error(err: GitError) -> ViewerError:
    """The viewer error of a failed git command."""
    if err.code == "git_timeout":
        return ViewerError(504, err.code, str(err))
    if err.code in {"invalid_tree", "not_found", "invalid_ref"}:
        return ViewerError(
            409 if err.code == "invalid_tree" else 404, err.code, str(err)
        )
    return ViewerError(500, err.code, str(err))


def cut_bytes(data: bytes, limit: int = MAX_DIFF_BYTES) -> tuple[str, bool]:
    """``data`` as text, cut at the last line end before ``limit`` bytes,
    and True when it was cut."""
    if len(data) <= limit:
        return data.decode("utf-8", "replace"), False
    end = data.rfind(b"\n", 0, limit)
    head = data[: end + 1] if end > 0 else data[:limit]
    return head.decode("utf-8", "replace"), True


def _message(text: str) -> tuple[str, str]:
    body = text.strip("\n")[:MAX_MESSAGE_CHARS]
    return body.split("\n", 1)[0][:200], body


async def log(git: Git, *, skip: int = 0, limit: int = DEFAULT_LOG) -> dict[str, Any]:
    """One page of the commits of ``main``, newest first."""
    head = await git.head()
    if head is None:
        return {"commits": [], "skip": skip, "limit": limit, "next_skip": None}
    # Each field ends with NUL: a commit message cannot hold one.
    out = await git.run(
        "log",
        "--no-color",
        "-z",
        f"--skip={skip}",
        f"--max-count={limit + 1}",
        "--format=%H%x00%aI%x00%an%x00%ae%x00%B",
        head,
        max_output=MAX_LOG_BYTES,
    )
    cut = len(out) > MAX_LOG_BYTES
    fields = out.split(b"\0")
    commits: list[dict[str, Any]] = []
    for start in range(0, len(fields) - _LOG_FIELDS + 1, _LOG_FIELDS):
        sha, time, name, email, message = (
            f.decode("utf-8", "replace") for f in fields[start : start + _LOG_FIELDS]
        )
        subject, body = _message(message)
        commits.append(
            {
                "id": sha.strip(),
                "time": time,
                "author": {"name": name[:200], "email": email[:200]},
                "subject": subject,
                "message": body,
            }
        )
    if cut:
        # The cap cut the output: the last commit can be incomplete. A
        # first commit above the cap stays, with its cut message.
        commits = (commits[:-1] or commits[:1])[:limit]
        return {
            "commits": commits,
            "skip": skip,
            "limit": limit,
            "next_skip": skip + len(commits) if commits else None,
            "truncated": True,
        }
    more = len(commits) > limit
    return {
        "commits": commits[:limit],
        "skip": skip,
        "limit": limit,
        "next_skip": skip + limit if more else None,
        "truncated": False,
    }


def _name_status(out: bytes) -> list[dict[str, str]]:
    items = [i.decode("utf-8", "replace") for i in out.split(b"\0")]
    files: list[dict[str, str]] = []
    index = 0
    while index + 1 < len(items):
        status, path = items[index], items[index + 1]
        index += 2
        if status:
            files.append({"status": status[:1], "path": path})
    return files


async def commit(git: Git, sha: str) -> dict[str, Any]:
    """One commit with its files and its diff against its parent."""
    try:
        full = await resolve(git, sha)
    except AgentGitError as err:
        raise ViewerError(404, "commit_not_found", f"no commit {sha[:64]!r}") from err
    meta = await git.run(
        "log",
        "--no-color",
        "-z",
        "--max-count=1",
        "--format=%H%x00%P%x00%aI%x00%an%x00%ae%x00%B",
        full,
    )
    fields = [f.decode("utf-8", "replace") for f in meta.split(b"\0")]
    _id, parents, time, name, email, message = (fields + [""] * _SHOW_FIELDS)[
        :_SHOW_FIELDS
    ]
    subject, body = _message(message)
    files = await git.run(
        "show", *_DIFF_OPTIONS, "--format=", "--name-status", "-z", full
    )
    patch = await git.run(
        "show",
        *_DIFF_OPTIONS,
        "--format=",
        "--patch",
        full,
        max_output=MAX_DIFF_BYTES,
    )
    diff, truncated = cut_bytes(patch)
    return {
        "id": full,
        "parents": parents.split(),
        "time": time,
        "author": {"name": name[:200], "email": email[:200]},
        "subject": subject,
        "message": body,
        "files": _name_status(files),
        "diff": diff,
        "truncated": truncated,
    }


async def changes(git: Git, tree: Path) -> dict[str, Any]:
    """The changes of the tree that no commit holds, with the diff against
    HEAD. The caller holds the repository lock.

    The diff compares HEAD with the vetted snapshot of the tree. The
    snapshot leaves out the protected files (the app restores them) and
    each file that the rules refuse: ``refused`` names those.
    """
    head = await git.head()
    if head is None:
        return {
            "head": None,
            "dirty": False,
            "files": [],
            "file_count": 0,
            "refused": [],
            "diff": "",
            "truncated": False,
            "too_many_files": False,
        }
    snap = await snapshot(git, tree)
    refused = [{"path": p, "reason": r} for p, r in snap.refused[:200]]
    count = len(snap.files) + len(snap.removed)
    if count > MAX_CHANGED_FILES:
        # No blob writes and no diff: one git process for each changed file
        # under the repository lock is too much.
        return {
            "head": head,
            "dirty": True,
            "files": await _changed_names(git, head, snap),
            "file_count": count,
            "refused": refused,
            "diff": "",
            "truncated": False,
            "too_many_files": True,
        }
    target = await git.tree_with(snap.files, snap.removed, snap.executable)
    names = await git.run("diff", *_DIFF_OPTIONS, "--name-status", "-z", head, target)
    patch = await git.run(
        "diff", *_DIFF_OPTIONS, head, target, max_output=MAX_DIFF_BYTES
    )
    diff, truncated = cut_bytes(patch)
    files = _name_status(names)
    return {
        "head": head,
        "dirty": bool(files or refused),
        "files": files,
        "file_count": len(files),
        "refused": refused,
        "diff": diff,
        "truncated": truncated,
        "too_many_files": False,
    }


async def _changed_names(git: Git, head: str, snap: Snapshot) -> list[dict[str, str]]:
    """The first ``MAX_CHANGED_NAMES`` changed files of ``snap`` by path,
    with the status ``A``, ``M`` or ``D``. One ``ls-tree`` names the files
    of HEAD: no blob write and no diff."""
    out = await git.run("ls-tree", "-r", "-z", "--name-only", "--full-tree", head)
    known = {n.decode("utf-8", "surrogateescape") for n in out.split(b"\0") if n}
    status = {p: "M" if p in known else "A" for p in snap.files}
    status.update(dict.fromkeys(snap.removed, "D"))
    return [
        {"status": status[p], "path": p} for p in sorted(status)[:MAX_CHANGED_NAMES]
    ]
