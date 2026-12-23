"""The export of a machine and its backup exclusions (design-machine
sections 5.8 and 11, TASK-210.7).

``incus export`` has no exclusions, so the app builds the export itself:
a gzip tar of the root file system of one version (a snapshot path on the
host), without the paths of ``PUT /backup``.

The agent controls each file in the snapshot, and the app reads it as
root. So the walk never follows a symbolic link: a link goes into the
archive as a link, never as the file that it points to. Each path of the
walk stays below the snapshot root.

Exclusion rules: each pattern is an absolute glob in the machine.
``*`` matches within one path segment, ``**`` matches any number of
segments (``PurePosixPath.full_match``). A match on a directory removes
the directory and everything below it. ``/var/cache/**`` keeps the empty
directory ``/var/cache``; ``/var/cache`` removes it too.
"""

from __future__ import annotations

import os
import tarfile
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import IO, Any

MAX_PATTERNS = 100
# gzip level 9 took about a minute for the stock Debian root on the VM;
# level 6 is the gzip default.
COMPRESS_LEVEL = 6
MAX_PATTERN_LENGTH = 1024


class ExcludeError(ValueError):
    """A bad ``PUT /backup`` body."""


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
        try:
            PurePosixPath("/").full_match(pattern)
        except ValueError as err:
            msg = f"the pattern {pattern!r} is not valid: {err}"
            raise ExcludeError(msg) from err
        if pattern not in found:
            found.append(pattern)
    return found


def excluded(path: str, patterns: Sequence[str]) -> bool:
    """True when the machine path ``path`` matches a pattern."""
    pure = PurePosixPath(path)
    return any(pure.full_match(p) for p in patterns)


def _numeric(info: tarfile.TarInfo) -> tarfile.TarInfo:
    """Keep the numeric owners only: the names of the host mean nothing in
    the machine."""
    info.uname = ""
    info.gname = ""
    return info


def _add(tar: tarfile.TarFile, full: str, path: str) -> None:
    """One entry, never with its content below it and never through a
    link."""
    tar.add(full, arcname=path.lstrip("/"), recursive=False, filter=_numeric)


def write_export(root: Path, patterns: Sequence[str], out: IO[bytes]) -> int:
    """Write the gzip tar of ``root`` to ``out``, without the excluded
    paths. Return the number of entries. The entries have paths relative
    to the root of the machine (``etc/hostname``)."""
    count = 0
    with tarfile.open(
        fileobj=out,
        mode="w|gz",
        format=tarfile.PAX_FORMAT,
        compresslevel=COMPRESS_LEVEL,
    ) as tar:
        for current, dirs, files in os.walk(root, followlinks=False):
            rel = os.path.relpath(current, root)
            machine_dir = "/" if rel == "." else f"/{rel}"
            kept_dirs: list[str] = []
            for name in sorted(dirs):
                path = f"{machine_dir.rstrip('/')}/{name}"
                if excluded(path, patterns):
                    continue
                full = os.path.join(current, name)  # noqa: PTH118
                # os.walk lists a link to a directory under dirs; it goes in
                # as a link and the walk does not enter it.
                tar.add(
                    full, arcname=path.lstrip("/"), recursive=False, filter=_numeric
                )
                count += 1
                if not os.path.islink(full):  # noqa: PTH114
                    kept_dirs.append(name)
            dirs[:] = kept_dirs
            for name in sorted(files):
                path = f"{machine_dir.rstrip('/')}/{name}"
                if excluded(path, patterns):
                    continue
                full = os.path.join(current, name)  # noqa: PTH118
                tar.add(
                    full, arcname=path.lstrip("/"), recursive=False, filter=_numeric
                )
                count += 1
    return count
