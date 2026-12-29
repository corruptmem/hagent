"""The version and the build data of the running app (TASK-285).

The version comes from the file ``VERSION`` of the repository layout. The
image build sets ``HAGENT_BUILD_COMMIT`` and ``HAGENT_BUILD_TIME``
(``deploy/standalone/``). A source run has no build data. A value that is
missing or has a wrong form is ``None``.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

COMMIT_ENV = "HAGENT_BUILD_COMMIT"
TIME_ENV = "HAGENT_BUILD_TIME"
# The image keeps the layout of the repository (/opt/hagent).
VERSION_FILE = Path(__file__).resolve().parents[4] / "VERSION"
_SHORT = 8
_VERSION = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}")
_COMMIT = re.compile(r"(?P<hash>[0-9a-f]{7,64})(?P<dirty>-dirty)?")


@dataclass(frozen=True, slots=True)
class BuildInfo:
    """What the management API says about the running build."""

    version: str | None = None
    commit: str | None = None
    built_at: str | None = None


def _version(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError, UnicodeDecodeError:
        return None
    return text if _VERSION.fullmatch(text) else None


def _commit(value: str) -> str | None:
    """The short commit, with ``-dirty`` when the sources had changes."""
    found = _COMMIT.fullmatch(value.strip())
    if found is None:
        return None
    return found["hash"][:_SHORT] + (found["dirty"] or "")


def _built_at(value: str) -> str | None:
    """An ISO 8601 time with a time zone, in UTC and in whole seconds."""
    try:
        time = datetime.fromisoformat(value.strip())
        if time.utcoffset() is None:
            return None
        return time.astimezone(UTC).isoformat(timespec="seconds")
    except ValueError, OverflowError:
        return None


def read_build_info(
    environ: Mapping[str, str] | None = None, version_file: Path = VERSION_FILE
) -> BuildInfo:
    """Read the build data. The app does this one time, at the start."""
    env = os.environ if environ is None else environ
    return BuildInfo(
        version=_version(version_file),
        commit=_commit(env.get(COMMIT_ENV, "")),
        built_at=_built_at(env.get(TIME_ENV, "")),
    )
