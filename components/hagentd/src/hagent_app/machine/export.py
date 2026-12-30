"""The export of a machine and its backup exclusions (design-machine
sections 5.8 and 11, TASK-210.7).

``incus export`` has no exclusions, so the app builds the export itself:
a gzip tar of the root file system of one version (a snapshot path on the
host), without the paths of ``PUT /backup``.

The agent controls each file in the snapshot, and the app reads it as
root. So the walk never follows a symbolic link: a link goes into the
archive as a link, never as the file that it points to. Each path of the
walk stays below the snapshot root. A special file goes in as its header:
the export never opens it.

The export runs as a process of its own (``export_process.py`` starts it):
``python -I export.py ROOT``, with ``{"exclude": [...], "max_bytes": N}`` as
JSON on its input. It writes the archive to its output. An error is one JSON
object on the error output. It imports only the standard library.

Exclusion rules: each pattern is an absolute glob in the machine.
``*`` matches within one path segment, ``**`` matches any number of
segments (``PurePosixPath.full_match``). A match on a directory removes
the directory and everything below it. ``/var/cache/**`` keeps the empty
directory ``/var/cache``; ``/var/cache`` removes it too.

``Exclusions`` matches segment by segment, and the walk keeps the state of
each folder. So the work for one name is at most one match for each segment
of the patterns. A character class (``[!0]``) matches within one segment too.

A folder that the walk cannot read ends the export with an error. So an
archive with its end is complete, and the check of the size saw each file.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import resource
import stat
import sys
import tarfile
import warnings
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import IO, Any, cast

MAX_PATTERNS = 100
# gzip level 9 took about a minute for the stock Debian root on the VM;
# level 6 is the gzip default.
COMPRESS_LEVEL = 6
MAX_PATTERN_LENGTH = 1024
PROCESS_MEMORY_BYTES = 1024 * 1024 * 1024

# The positions in each pattern that the path of a folder reached.
type State = tuple[frozenset[int], ...]


class ExcludeError(ValueError):
    """A bad ``PUT /backup`` body."""


class ExportError(Exception):
    """An export that the app refuses. ``code`` is a stable identifier."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def parse_exclude(body: Any) -> list[str]:
    """The exclusion list of a ``PUT /backup`` body. Raise
    ``ExcludeError``."""
    if not isinstance(body, dict) or set(body) != {"exclude"}:
        msg = 'the body must be {"exclude": [...]}'
        raise ExcludeError(msg)
    patterns = body["exclude"]
    if not isinstance(patterns, list):
        msg = "exclude must be a list"
        raise ExcludeError(msg)
    if len(patterns) > MAX_PATTERNS:
        msg = f"exclude holds at most {MAX_PATTERNS} patterns"
        raise ExcludeError(msg)
    found: list[str] = []
    for pattern in patterns:
        if not isinstance(pattern, str) or not pattern.startswith("/"):
            msg = "each pattern must be an absolute path in the machine"
            raise ExcludeError(msg)
        if len(pattern) > MAX_PATTERN_LENGTH or "\x00" in pattern:
            msg = f"a pattern has at most {MAX_PATTERN_LENGTH} characters"
            raise ExcludeError(msg)
        if ".." in pattern.split("/"):
            msg = "a pattern must not hold '..'"
            raise ExcludeError(msg)
        if pattern not in found:
            found.append(pattern)
    return found


_NEVER = re.compile(r"(?!)")


class _Pattern:
    """The segments of one pattern. ``None`` is ``**``. ``fnmatch`` makes an
    expression that never goes back, so the match of one name is short."""

    def __init__(self, pattern: str) -> None:
        self._segments: list[re.Pattern[str] | None] = []
        with warnings.catch_warnings():
            # ``[[`` in a class gives a warning.
            warnings.simplefilter("ignore")
            if pattern.startswith("//") and not pattern.startswith("///"):
                # POSIX gives a path with exactly two slashes at its start a
                # meaning of its own. No path in the machine has them.
                self._segments.append(_NEVER)
            for part in pattern.split("/"):
                if part in ("", "."):
                    continue
                if part != "**":
                    self._segments.append(re.compile(fnmatch.translate(part)))
                elif not self._segments or self._segments[-1] is not None:
                    self._segments.append(None)
        self.end = len(self._segments)

    def reach(self, position: int) -> Iterator[int]:
        """``position``, and the next one after a ``**`` that matches no
        segment. A ``**`` at the end matches at least one segment."""
        yield position
        if position < self.end - 1 and self._segments[position] is None:
            yield position + 1

    def step(self, positions: frozenset[int], name: str) -> frozenset[int]:
        """The positions after one more segment of the path."""
        found: set[int] = set()
        for position in positions:
            if position == self.end:
                continue
            segment = self._segments[position]
            if segment is None:
                found.update(self.reach(position))
                if position == self.end - 1:
                    found.add(self.end)
            elif segment.match(name):
                found.update(self.reach(position + 1))
        return frozenset(found)


class Exclusions:
    """The patterns of ``PUT /backup``, matched one path segment at a
    time."""

    def __init__(self, patterns: Sequence[str]) -> None:
        self._patterns = [_Pattern(p) for p in patterns]
        self.root: State = tuple(frozenset(p.reach(0)) for p in self._patterns)

    def step(self, state: State, name: str) -> tuple[State, bool]:
        """The state of ``name`` in a folder with ``state``, and whether a
        pattern matches its path."""
        pairs = list(zip(self._patterns, state, strict=True))
        new = tuple(p.step(at, name) if at else at for p, at in pairs)
        return new, any(p.end in at for p, at in zip(self._patterns, new, strict=True))


def excluded(path: str, patterns: Sequence[str]) -> bool:
    """True when the machine path ``path`` matches a pattern."""
    exclusions = Exclusions(patterns)
    state, matched = exclusions.root, False
    for name in path.strip("/").split("/"):
        state, matched = exclusions.step(state, name)
    return matched


def _raise(error: OSError) -> None:
    raise error


def _walk(root: Path, exclusions: Exclusions) -> Iterator[tuple[str, str]]:
    """The full path and the machine path (with no first slash) of each entry
    below ``root`` that no pattern matches. A folder comes before its
    content. Raise ``OSError`` for a folder that has no list."""
    states = {"": exclusions.root}
    for current, dirs, files in os.walk(root, onerror=_raise, followlinks=False):
        rel = os.path.relpath(current, root)
        prefix = "" if rel == "." else f"{rel}/"
        state = states.pop(prefix)
        kept_dirs: list[str] = []
        for name in sorted(dirs):
            new, matched = exclusions.step(state, name)
            if matched:
                continue
            full = os.path.join(current, name)  # noqa: PTH118
            yield full, prefix + name
            # os.walk lists a link to a directory under dirs; it goes in
            # as a link and the walk does not enter it.
            if not os.path.islink(full):  # noqa: PTH114
                kept_dirs.append(name)
                states[f"{prefix}{name}/"] = new
        dirs[:] = kept_dirs
        for name in sorted(files):
            if not exclusions.step(state, name)[1]:
                yield os.path.join(current, name), prefix + name  # noqa: PTH118


def _check_size(root: Path, exclusions: Exclusions, max_bytes: int) -> None:
    """Raise ``ExportError`` when the files hold more than ``max_bytes``. The
    size of a sparse file counts in full, because the archive holds it in
    full. A snapshot never changes, so the check holds for the archive."""
    total = 0
    linked: set[tuple[int, int]] = set()
    for full, _path in _walk(root, exclusions):
        found = os.lstat(full)
        if not stat.S_ISREG(found.st_mode):
            continue
        if found.st_nlink > 1:
            # The archive holds the content of a hard link once.
            if (found.st_dev, found.st_ino) in linked:
                continue
            linked.add((found.st_dev, found.st_ino))
        total += found.st_size
        if total > max_bytes:
            msg = (
                f"the files of this version have more than {max_bytes // 1024**3} GiB."
                " Exclude large files with PUT /backup in the machine"
            )
            raise ExportError("too_large", msg)


def _add(tar: tarfile.TarFile, full: str, path: str) -> bool:
    """Add one entry, never with its content below it and never through a
    link. A socket has no entry in a tar file."""
    # The type stub does not say that a socket gives None.
    info = cast("tarfile.TarInfo | None", tar.gettarinfo(full, arcname=path))
    if info is None:
        return False
    # Keep the numeric owners only: the names of the host mean nothing in the
    # machine.
    info.uname = info.gname = ""
    if info.isreg():
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        with os.fdopen(os.open(full, flags), "rb") as file:
            tar.addfile(info, file)
    else:
        tar.addfile(info)
    # tarfile keeps each entry, which an export does not need.
    cast("Any", tar).members.clear()
    return True


def write_export(
    root: Path,
    patterns: Sequence[str],
    out: IO[bytes],
    max_bytes: int | None = None,
) -> int:
    """Write the gzip tar of ``root`` to ``out``, without the excluded
    paths. Return the number of entries. The entries have paths relative
    to the root of the machine (``etc/hostname``). Raise ``ExportError``
    before the first byte when the files hold more than ``max_bytes``."""
    exclusions = Exclusions(patterns)
    if max_bytes is not None:
        _check_size(root, exclusions, max_bytes)
    count = 0
    with tarfile.open(
        fileobj=out,
        mode="w|gz",
        format=tarfile.PAX_FORMAT,
        compresslevel=COMPRESS_LEVEL,
    ) as tar:
        for full, path in _walk(root, exclusions):
            count += _add(tar, full, path)
    return count


def main() -> int:
    resource.setrlimit(resource.RLIMIT_AS, (PROCESS_MEMORY_BYTES, PROCESS_MEMORY_BYTES))
    order = json.load(sys.stdin)
    try:
        write_export(
            Path(sys.argv[1]), order["exclude"], sys.stdout.buffer, order["max_bytes"]
        )
        sys.stdout.buffer.flush()
    except ExportError as err:
        error = {"code": err.code, "message": err.message}
    except MemoryError:
        error = {"code": "too_large", "message": "the export needs too much memory"}
    except OSError as err:
        # No path: the machine controls it.
        error = {
            "code": "export_failed",
            "message": f"the export could not read a file ({err.strerror})",
        }
    else:
        return 0
    sys.stderr.write(json.dumps(error))
    sys.stderr.flush()
    # The archive has no end now: write nothing more of it.
    os._exit(1)


if __name__ == "__main__":
    sys.exit(main())
