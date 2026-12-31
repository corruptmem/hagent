"""One change of config files of HA (TASK-300): the access of the request kind
``file_change``. This module is pure.

The row holds the paths and the digests. The table ``machine_request_files``
holds the old and the new content, so that a list of requests stays small.

Terms:

- **Base**: the digest of a file when the agent sent the change, or ``None`` for
  a new file. The old content is also what an undo puts back.
- **No undo**: why an undo of the change cannot work, or ``None``. A repair of a
  broken file has none, because an undo passes the same checks as a change.
- **Digest** of the change: one digest over each path, each base, each new digest and
  **no undo** (``change_digest``). The approval names it.
- **Started**: the pending operation (``operations.py``). The app has at most
  one for all agents (the index ``machine_requests_file_operation``).
- **Needs**: the actions that make the content active in HA (``reload``), and the
  domains that only a restart loads (``restart``). The check of HA gives it.
- **Active**: HA uses the content that is on the disk. ``None`` before the first
  write.
- **Problem**: why the last approval or the last undo wrote nothing.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Self

from hagent_app.ha.config_files import HA_WRITES, change_digest

_NO_NEEDS: Mapping[str, Any] = {
    "reload": [],
    "restart": [],
    "unused": [],
    "unchecked": [],
}


@dataclass(frozen=True, slots=True)
class FileRow:
    """One file of a change."""

    path: str
    base: str | None
    digest: str | None

    @property
    def action(self) -> str:
        if self.base is None:
            return "add"
        return "delete" if self.digest is None else "edit"


def needs_of(answer: Mapping[str, Any]) -> dict[str, Any]:
    """The needs in an answer of the integration. Only texts pass."""
    return {
        key: [str(v)[:200] for v in answer.get(key) or [] if isinstance(v, str)][:100]
        for key in _NO_NEEDS
    }


def title_of(facts: Mapping[str, Any]) -> str:
    """The app text of the card, from ``FileChange.facts``."""
    count = len(facts["files"])
    what = "1 config file" if count == 1 else f"{count} config files"
    return f"Config file request: change {what} of Home Assistant"


@dataclass(frozen=True, slots=True)
class FileChange:
    """One change. A change of the row is a new object."""

    files: tuple[FileRow, ...]
    needs: Mapping[str, Any] = field(default_factory=lambda: dict(_NO_NEEDS))
    started: Mapping[str, Any] | None = None
    active: bool | None = None
    boot: str | None = None
    problem: Mapping[str, Any] | None = None
    no_undo: str | None = None

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Self:
        return cls(
            files=tuple(FileRow(**f) for f in data["files"]),
            needs=data["needs"],
            started=data.get("started"),
            active=data.get("active"),
            boot=data.get("boot"),
            problem=data.get("problem"),
            no_undo=data.get("no_undo"),
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "files": [asdict(f) for f in self.files],
            "needs": dict(self.needs),
            "started": self.started,
            "active": self.active,
            "boot": self.boot,
            "problem": self.problem,
            "no_undo": self.no_undo,
        }

    @property
    def digest(self) -> str:
        files = ((f.path, f.base, f.digest) for f in self.files)
        return change_digest(files, self.no_undo)

    @property
    def operation(self) -> str | None:
        """The ID of the pending operation."""
        return None if self.started is None else self.started["id"]

    @property
    def undoing(self) -> bool:
        """True if the pending operation is an undo."""
        return self.started is not None and bool(self.started.get("undo"))

    def facts(self) -> dict[str, Any]:
        """The change without its content."""
        return {
            "files": [
                {**asdict(f), "action": f.action, "ha_writes": f.path in HA_WRITES}
                for f in self.files
            ],
            "digest": self.digest,
            **self.needs,
            "no_undo": self.no_undo,
            "active": self.active,
            "problem": self.problem,
            "writing": self.started is not None,
            "operation": self.operation,
            "undoing": self.undoing,
        }

    def same(self, other: FileChange) -> bool:
        """True if both bring the same files to the same content."""
        return set(self.files) == set(other.files)

    def with_started(self, started: Mapping[str, Any] | None) -> Self:
        return replace(self, started=started)

    def written(self, needs: Mapping[str, Any], boot: str | None) -> Self:
        """The change after a write or an undo."""
        idle = not needs["reload"] and not needs["restart"]
        return replace(self, needs=needs, boot=boot, active=idle, problem=None)

    def with_undo_state(self, no_undo: object) -> Self:
        """The change after a check that found another state of the undo. The digest
        changes, so an approval of before does not count."""
        return replace(self, no_undo=no_undo if isinstance(no_undo, str) else None)

    def reloaded(self) -> Self:
        """The change after the reload actions."""
        needs = {**self.needs, "reload": []}
        return replace(self, needs=needs, active=not needs["restart"])

    def restarted(self) -> Self:
        """The change after a new start of HA."""
        needs = {**self.needs, "reload": [], "restart": []}
        return replace(self, needs=needs, active=True)

    def with_problem(self, code: str, message: str, at: str) -> Self:
        problem = {"code": code, "message": message, "at": at, "undo": self.undoing}
        return replace(self, problem=problem)
