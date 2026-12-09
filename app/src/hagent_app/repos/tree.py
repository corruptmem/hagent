"""Reads and writes of the working tree by the app (design-code-first 5.4).

The code of the agent controls the working tree. It can make symlinks,
hard links, FIFOs and folders in place of files. The app reads and writes
the tree as root. So this module treats each entry of the tree as hostile:

1. It opens the folders one by one from the tree root, with
   ``O_NOFOLLOW`` and ``O_DIRECTORY``. A symlink on the path fails the
   read. No path text is given to the kernel as a whole.
2. A read accepts a regular file only. It refuses a file with more than
   one hard link and a file on another file system than the tree (a bind
   mount). It refuses a file whose mode is not 0600. It reads at most a
   size limit.
3. A write goes to a new temporary file in the target folder, and then
   ``os.replace`` moves it into place. The replace never follows a
   symlink. A write first removes an entry that is in the way: a symlink,
   a file in place of a folder, or a folder in place of a file.
4. With an owner UID, each new file and folder belongs to that UID (the
   outer UID of the agent, design-code-first 5.1).

A refused read returns a ``Refusal`` with a reason. It never returns the
content of the entry, so a link to an app file cannot copy that file into
an error text.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import secrets
import shutil
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_NEW_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
_TEMP_PREFIX = ".hagent-tmp-"

type RefusalReason = Literal[
    "missing",
    "symlink",
    "hard_link",
    "not_a_file",
    "too_large",
    "other_device",
    "mode",
]
# The mode of each file that the app writes. A read refuses another mode.
FILE_MODE = 0o600
# The smallest request of one read. A read asks for the file size, not for
# the limit: ``os.read`` allocates the whole request before it reads, and a
# brain file limit is 16 or 64 MiB (TASK-192).
READ_CHUNK = 64 * 1024
# The mode of a file that the owner can run (git mode 100755).
EXEC_MODE = 0o700


@dataclass(frozen=True, slots=True)
class Refusal:
    """A read that the rules refused. ``reason`` says why."""

    reason: RefusalReason
    # The bytes of a file that the read refused only for its mode, else
    # None. The sync compares them with the approved content. A caller must
    # never return them as the result of a read.
    data: bytes | None = field(default=None, compare=False, repr=False)


# The length of a SHA-256 object ID in hex.
_SHA256_LENGTH = 64


def blob_id(data: bytes, length: int) -> str:
    """The git object ID of a blob with ``data``. ``length`` is the length
    of an object ID of the repository: 64 for SHA-256, else SHA-1. The hash
    reads ``data`` in place and makes no copy of it."""
    digest = (
        hashlib.sha256()
        if length == _SHA256_LENGTH
        else hashlib.sha1(usedforsecurity=False)
    )
    digest.update(f"blob {len(data)}\0".encode())
    digest.update(data)
    return digest.hexdigest()


class TreeError(RuntimeError):
    """A write to the tree failed."""


def _parts(path: str) -> list[str]:
    parts = path.split("/")
    if not parts or any(p in {"", ".", ".."} for p in parts):
        msg = f"not a tree path: {path!r}"
        raise ValueError(msg)
    return parts


def _open_root(tree: Path) -> int:
    return os.open(tree, _DIR_FLAGS)


def _refusal_of(dir_fd: int, name: str) -> Refusal:
    """The reason that ``name`` in ``dir_fd`` is not a readable entry."""
    try:
        info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return Refusal("missing")
    except OSError:
        return Refusal("not_a_file")
    if stat.S_ISLNK(info.st_mode):
        return Refusal("symlink")
    return Refusal("not_a_file")


def _read_open(
    fd: int, root_dev: int, limit: int, *, any_mode: bool = False
) -> tuple[bytes | Refusal, int]:
    """The content of the open file ``fd``, or a refusal, and its
    ``st_mode``.

    ``any_mode`` accepts each file mode (the reload copy of code files).
    """
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        return Refusal("not_a_file"), info.st_mode
    if info.st_nlink != 1:
        return Refusal("hard_link"), info.st_mode
    if info.st_dev != root_dev:
        return Refusal("other_device"), info.st_mode
    mode_ok = any_mode or stat.S_IMODE(info.st_mode) == FILE_MODE
    too_large = Refusal("too_large") if mode_ok else Refusal("mode")
    if info.st_size > limit:
        return too_large, info.st_mode
    data = b""
    while len(data) <= limit:
        # One byte past the size finds a file that grew since the fstat.
        want = max(info.st_size + 1 - len(data), READ_CHUNK)
        chunk = os.read(fd, min(limit + 1 - len(data), want))
        if not chunk:
            break
        data += chunk
    if len(data) > limit:
        return too_large, info.st_mode
    # A wrong mode keeps the bytes, so the sync can also see a change.
    return (data if mode_ok else Refusal("mode", data)), info.st_mode


def _read(
    tree: Path, path: str, limit: int, *, any_mode: bool
) -> tuple[bytes | Refusal, int]:
    """The read of ``read_file``, with the ``st_mode`` of the open file (0
    when the read stops before it opens the file)."""
    parts = _parts(path)
    root_fd = _open_root(tree)
    fds = [root_fd]
    try:
        root_dev = os.fstat(root_fd).st_dev
        for name in parts[:-1]:
            try:
                fds.append(os.open(name, _DIR_FLAGS, dir_fd=fds[-1]))
            except OSError:
                return _refusal_of(fds[-1], name), 0
        try:
            fd = os.open(parts[-1], _FILE_FLAGS, dir_fd=fds[-1])
        except OSError:
            return _refusal_of(fds[-1], parts[-1]), 0
        try:
            return _read_open(fd, root_dev, limit, any_mode=any_mode)
        finally:
            os.close(fd)
    finally:
        for fd in reversed(fds):
            os.close(fd)


def read_file(
    tree: Path, path: str, limit: int, *, any_mode: bool = False
) -> bytes | Refusal:
    """The content of the regular file ``path`` in ``tree``, or a refusal.

    ``any_mode`` drops the mode rule (2. above) and keeps every other rule.
    The code of the agent writes its files with the modes that it chooses,
    so the reload copy of code files uses it (design-code-first 5.4).
    """
    return _read(tree, path, limit, any_mode=any_mode)[0]


def read_code_file(tree: Path, path: str, limit: int) -> tuple[bytes, bool] | Refusal:
    """The content of the regular file ``path`` in ``tree`` with any mode,
    and True when its owner can run it (``S_IXUSR``, the rule of git for
    the mode 100755), or a refusal. The bit comes from the same ``fstat``
    as the other rules (TASK-205: ``git.commit`` keeps it)."""
    data, mode = _read(tree, path, limit, any_mode=True)
    if isinstance(data, Refusal):
        return data
    return data, bool(mode & stat.S_IXUSR)


def read_link(tree: Path, path: str) -> bytes | Refusal:
    """The target of the symlink ``path`` in ``tree``, or a refusal. The
    folders on the way open with ``O_NOFOLLOW``, as for ``read_file``. An
    entry that is not a symlink gives ``Refusal("not_a_file")``."""
    parts = _parts(path)
    fds = [_open_root(tree)]
    try:
        for name in parts[:-1]:
            try:
                fds.append(os.open(name, _DIR_FLAGS, dir_fd=fds[-1]))
            except OSError:
                return _refusal_of(fds[-1], name)
        try:
            return os.readlink(os.fsencode(parts[-1]), dir_fd=fds[-1])
        except FileNotFoundError:
            return Refusal("missing")
        except OSError:
            return Refusal("not_a_file")
    finally:
        for fd in reversed(fds):
            os.close(fd)


def _remove(dir_fd: int, name: str) -> None:
    """Remove the entry ``name``: a file, a link or a whole folder."""
    try:
        info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(info.st_mode):
        # rmtree with dir_fd uses descriptors and follows no symlink.
        shutil.rmtree(name, dir_fd=dir_fd)
    else:
        os.unlink(name, dir_fd=dir_fd)


def _chown(fd: int, owner: int | None) -> None:
    if owner is not None:
        os.fchown(fd, owner, owner)


def _open_folder(dir_fd: int, name: str, owner: int | None) -> int:
    """Open the folder ``name`` in ``dir_fd``. Make it, or replace an entry
    that is not a folder."""
    try:
        return os.open(name, _DIR_FLAGS, dir_fd=dir_fd)
    except FileNotFoundError:
        pass
    except OSError as err:
        if err.errno not in {errno.ELOOP, errno.ENOTDIR}:
            raise
        _remove(dir_fd, name)
    os.mkdir(name, 0o700, dir_fd=dir_fd)
    fd = os.open(name, _DIR_FLAGS, dir_fd=dir_fd)
    _chown(fd, owner)
    return fd


def make_folder(tree: Path, path: str, owner: int | None) -> None:
    """Make the folder ``path`` in ``tree`` and each folder above it."""
    root_fd = _open_root(tree)
    fds = [root_fd]
    try:
        for name in _parts(path):
            fds.append(_open_folder(fds[-1], name, owner))
    finally:
        for fd in reversed(fds):
            os.close(fd)


def write_file(
    tree: Path,
    path: str,
    data: bytes,
    owner: int | None,
    *,
    executable: bool = False,
) -> None:
    """Write ``data`` to ``path`` in ``tree``, atomically (mode 0600, or
    0700 with ``executable``: the owner can run it, so a later commit keeps
    the git mode 100755, TASK-216).

    It makes the folders above the file. It removes an entry that is in the
    way. Raise ``TreeError`` when the write fails.
    """
    parts = _parts(path)
    try:
        root_fd = _open_root(tree)
    except OSError as err:
        msg = f"cannot open the working tree: {err.strerror}"
        raise TreeError(msg) from err
    fds = [root_fd]
    try:
        for name in parts[:-1]:
            fds.append(_open_folder(fds[-1], name, owner))
        _replace(
            fds[-1], parts[-1], data, owner, EXEC_MODE if executable else FILE_MODE
        )
    except OSError as err:
        msg = f"cannot write {path}: {err.strerror}"
        raise TreeError(msg) from err
    finally:
        for fd in reversed(fds):
            os.close(fd)


def _replace(dir_fd: int, name: str, data: bytes, owner: int | None, mode: int) -> None:
    temp = _TEMP_PREFIX + secrets.token_hex(8)
    fd = os.open(temp, _NEW_FLAGS, mode, dir_fd=dir_fd)
    try:
        try:
            _chown(fd, owner)
            # The umask can remove bits from the mode of os.open.
            os.fchmod(fd, mode)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view) :]
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.replace(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except OSError as err:
            if err.errno not in {errno.EISDIR, errno.ENOTEMPTY, errno.EEXIST}:
                raise
            # A folder is in the way. Remove it, then move the file in.
            _remove(dir_fd, name)
            os.replace(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp, dir_fd=dir_fd)
        raise


def remove_path(tree: Path, path: str) -> bool:
    """Remove the entry ``path`` in ``tree``: a file, a link or a whole
    folder. It opens each folder above it with ``O_NOFOLLOW``, so a symlink
    on the way fails the removal. Return False for a missing entry. Raise
    ``TreeError`` when the removal fails."""
    parts = _parts(path)
    try:
        root_fd = _open_root(tree)
    except OSError as err:
        msg = f"cannot open the working tree: {err.strerror}"
        raise TreeError(msg) from err
    fds = [root_fd]
    try:
        for name in parts[:-1]:
            try:
                fds.append(os.open(name, _DIR_FLAGS, dir_fd=fds[-1]))
            except FileNotFoundError:
                return False
        try:
            os.stat(parts[-1], dir_fd=fds[-1], follow_symlinks=False)
        except FileNotFoundError:
            return False
        _remove(fds[-1], parts[-1])
    except OSError as err:
        msg = f"cannot remove {path}: {err.strerror}"
        raise TreeError(msg) from err
    finally:
        for fd in reversed(fds):
            os.close(fd)
    return True


def prepare_root(tree: Path, owner: int | None) -> None:
    """Make the tree root folder (mode 0700), owned by ``owner``.

    The parent folder belongs to the app, so the code of the agent cannot
    replace the root itself.
    """
    with contextlib.suppress(FileExistsError):
        tree.mkdir(mode=0o700)
    fd = _open_root(tree)
    try:
        _chown(fd, owner)
        os.fchmod(fd, 0o700)
    finally:
        os.close(fd)
