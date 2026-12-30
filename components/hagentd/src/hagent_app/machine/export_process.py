"""The process of a version export (``export.py``) and its limits.

A root file system comes from the machine, so its export can be long: many
files, large files, sparse files. In a process of its own it never holds the
interpreter lock of the app, and a kill ends it at each point.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from collections.abc import AsyncGenerator, Mapping, Sequence
from pathlib import Path
from typing import Any

from hagent_app.machine import export
from hagent_app.machine.export import ExportError

PROGRAM = Path(export.__file__)
# The bytes of the files of one export, before the compression. A sparse file
# counts in full.
EXPORT_BYTES = 256 * 1024**3
_CHUNK = 64 * 1024
_ERROR_BYTES = 64 * 1024


async def export_chunks(root: Path, patterns: Sequence[str]) -> AsyncGenerator[bytes]:
    """The gzip tar of ``root`` in parts. Raise ``ExportError``: with
    ``too_large`` before the first part, with ``export_failed`` at each point.
    The end of the generator (``aclose``) kills the process. The caller sets
    the time limit, because its own work between two parts counts too."""
    async with contextlib.aclosing(_run(root, {"exclude": list(patterns)}, {})) as run:
        async for chunk in run:
            yield chunk


async def whole_chunks(root: Path, done: dict[str, int]) -> AsyncGenerator[bytes]:
    """The archive of ``root`` for a new machine (``export.write_whole``), as
    ``export_chunks``. At the end, ``done`` gets ``data``: the bytes of the data in
    the files. An archive that is too large fails at its limit."""
    async with contextlib.aclosing(_run(root, {"whole": True}, done)) as run:
        async for chunk in run:
            yield chunk


async def _run(
    root: Path, order: Mapping[str, Any], done: dict[str, int]
) -> AsyncGenerator[bytes]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        str(PROGRAM),
        str(root),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={},
    )
    assert process.stdin is not None  # noqa: S101 - a pipe
    assert process.stdout is not None  # noqa: S101 - a pipe
    assert process.stderr is not None  # noqa: S101 - a pipe
    try:
        process.stdin.write(json.dumps({**order, "max_bytes": EXPORT_BYTES}).encode())
        with contextlib.suppress(ConnectionError):
            await process.stdin.drain()
        process.stdin.close()
        while chunk := await process.stdout.read(_CHUNK):
            yield chunk
        error = await process.stderr.read(_ERROR_BYTES)
        code = await process.wait()
        if code != 0:
            raise _error(error, code)
        if order.get("whole"):
            done.update(json.loads(error))
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        # Read the rest of the pipes: asyncio closes a pipe only at its end.
        await asyncio.shield(process.communicate())


def _error(raw: bytes, code: int) -> ExportError:
    try:
        found = json.loads(raw)
        return ExportError(str(found["code"]), str(found["message"]))
    except ValueError, TypeError, KeyError:
        return ExportError("export_failed", f"the export stopped with code {code}")
