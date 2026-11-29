"""The memory store of a code turn: ``knowledge/memory/`` behind the tool
executor (TASK-66.19, design-code-first 11.3 and 19).

The memory of a code agent is ``knowledge/`` in its tree (TASK-66.18). The
harness ``Memory`` capability gives the model notebook tools
(``write_memory``, ``read_memory``, ``delete_memory``, ``search_memory``).
``TreeMemoryStore`` keeps the notebook files in ``knowledge/memory/``, so
the memory stays in one place, and the agent commits it with its other
files.

Each read, write, removal and listing is a call of a tree tool of the
executor (``tree.read_file``, ``tree.write_file``, ``tree.remove_path``,
``tree.list_directory``) through the gate of the turn
(``code/repo_tools.py``). So it gets the scope check, the protected paths,
the tree quota, the audit row of each change and the tool call count. The
file changes go through ``RepoFiles``, as the file tools do: atomic, with
no symlink, and owned by the outer UID of the agent.

The version of a file is the SHA-256 of its text. A write or a removal
with another expected version fails with ``MemoryConflictError``. The
store keeps no operation records, so a replayed write runs again.
"""

from __future__ import annotations

import hashlib
import posixpath
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic_ai_harness.memory import (
    MemoryConflictError,
    MemoryFile,
    MemoryMutation,
    MemoryOperation,
)
from pydantic_ai_harness.memory._store import validate_store_path

from hagent_app.code.tree_workspace import ROOT

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from hagent_app.code.repo_tools import Gate
    from hagent_app.code.repo_workspace import RepoFiles

MEMORY_FOLDER = "knowledge/memory"
# The most files that one listing walks.
MAX_LISTED = 1000


class MemoryRefusedError(RuntimeError):
    """The tool executor refused a call of the memory store."""


def _version(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass
class _Found:
    """The result of a handler, so that a refusal text is not data."""

    value: Any


@dataclass
class TreeMemoryStore:
    """The notebook files in ``folder`` of the tree, behind ``gate``."""

    gate: Gate
    files: RepoFiles
    folder: str = MEMORY_FOLDER

    def _path(self, path: str) -> str:
        validate_store_path(path)
        return f"{ROOT}/{self.folder}/{path}"

    async def _call(
        self, name: str, arguments: dict[str, Any], run: Callable[[], Awaitable[Any]]
    ) -> Any:
        async def handler() -> _Found:
            try:
                return _Found(await run())
            except MemoryConflictError as err:
                # A conflict is an answer of the store, not a tool failure.
                return _Found(err)

        result = await self.gate.call(name, arguments, handler)
        if not isinstance(result, _Found):
            raise MemoryRefusedError(str(result))
        if isinstance(result.value, MemoryConflictError):
            raise result.value
        return result.value

    async def _read(self, full: str) -> bytes | None:
        try:
            return await self.files.read_bytes(full)
        except FileNotFoundError:
            return None

    async def read(self, path: str, *, max_chars: int) -> MemoryFile | None:
        full = self._path(path)
        data = await self._call(
            "tree.read_file", {"path": full}, lambda: self._read(full)
        )
        if data is None:
            return None
        text = data.decode("utf-8", errors="replace")
        return MemoryFile(
            content=text[:max_chars],
            version=_version(data),
            operation_id=None,
            truncated=len(text) > max_chars,
        )

    async def get_operation(self, operation: MemoryOperation) -> MemoryMutation | None:
        return None

    async def _check(self, full: str, expected: str | None) -> bool:
        """Raise ``MemoryConflictError`` when the current version is not
        ``expected``. Return True when the file exists."""
        data = await self._read(full)
        current = None if data is None else _version(data)
        if current != expected:
            msg = f"the memory file changed: version {current}, expected {expected}"
            raise MemoryConflictError(msg)
        return data is not None

    async def _make_folders(self, full: str) -> None:
        parent = posixpath.dirname(full)
        missing: list[str] = []
        while parent and parent != ROOT and not await self.files.exists(parent):
            missing.append(parent)
            parent = posixpath.dirname(parent)
        for folder in reversed(missing):
            await self.files.make_dir(folder)

    async def write(
        self,
        path: str,
        content: str,
        *,
        expected_version: str | None,
        operation: MemoryOperation | None = None,
    ) -> MemoryMutation:
        full = self._path(path)
        data = content.encode("utf-8")
        # Refuse a stale write before the executor call, so that it leaves
        # no audit row of a write. The check in the call holds the result.
        await self._check(full, expected_version)

        async def run() -> bool:
            existed = await self._check(full, expected_version)
            await self._make_folders(full)
            await self.files.write_bytes(full, data)
            return existed

        existed = await self._call(
            "tree.write_file", {"path": full, "content": content}, run
        )
        return MemoryMutation(version=_version(data), replayed=False, existed=existed)

    async def delete(
        self,
        path: str,
        *,
        expected_version: str | None,
        operation: MemoryOperation | None = None,
    ) -> MemoryMutation:
        full = self._path(path)
        await self._check(full, expected_version)

        async def run() -> bool:
            existed = await self._check(full, expected_version)
            if existed:
                await self.files.remove(full)
            return existed

        existed = await self._call("tree.remove_path", {"path": full}, run)
        return MemoryMutation(version=None, replayed=False, existed=existed)

    async def _walk(self, prefix: str, limit: int) -> list[str]:
        root = f"{ROOT}/{self.folder}"
        found: list[str] = []
        stack = [root]
        while stack and len(found) < MAX_LISTED:
            folder = stack.pop()
            try:
                entries = await self.files.list_dir(folder)
            except FileNotFoundError, NotADirectoryError:
                continue
            for entry in entries:
                full = f"{folder}/{entry.name}"
                if entry.is_dir:
                    stack.append(full)
                else:
                    found.append(full.removeprefix(root + "/"))
        return sorted(p for p in found if p.startswith(prefix))[:limit]

    async def list_paths(self, prefix: str = "", *, limit: int) -> list[str]:
        root = f"{ROOT}/{self.folder}"
        paths: list[str] = await self._call(
            "tree.list_directory", {"path": root}, lambda: self._walk(prefix, limit)
        )
        return paths

    async def list_child_paths(self, prefix: str, *, limit: int) -> list[str]:
        paths = await self.list_paths(prefix, limit=MAX_LISTED)
        return [p for p in paths if "/" not in p.removeprefix(prefix)][:limit]
