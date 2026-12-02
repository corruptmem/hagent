"""The backup control socket of the app (TASK-135).

The Supervisor runs ``backup_pre`` and ``backup_post`` in the app container.
They are separate processes, so they reach the running app through a Unix
socket: the **control socket**. Only processes in the container can open
it (its folder is ``/run``, which the sandbox does not see), and only the
root user can connect (mode 0600). It is not an HTTP route: Ingress would
let each HA user pause the app.

Protocol: the client sends one line with one command and reads one JSON
line back: ``{"ok": true}`` or ``{"ok": false, "error": "..."}``.

- ``pause``: pause the git write commands (``hagent_app.backup.gate``) and
  wait until no write command runs. The pause ends with ``resume``, with
  the app stop, or after ``PAUSE_MAX_SECONDS`` (a backup that never runs
  ``backup_post`` does not stop the agents for good). At that last end, the
  app also removes the snapshots, which ``backup_post`` did not remove.
- ``resume``: end the pause.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hagent_app.backup.gate import GIT_WRITES, PauseTimeoutError, WriteGate
from hagent_app.backup.snapshot import database_files, remove_snapshots

if TYPE_CHECKING:
    from hagent_app.app import AppContext

_LOG = logging.getLogger(__name__)

DEFAULT_SOCKET = "/run/hagent/control.sock"
SOCKET_ENV = "HAGENT_CONTROL_SOCKET"
# The most seconds that a pause waits for the running write commands. A
# repack can take up to 120 s (``hagent_app.repos.git.REPACK_SECONDS``).
PAUSE_WAIT_SECONDS = 150.0
# The most seconds of one pause. Then the app resumes by itself.
PAUSE_MAX_SECONDS = 1800.0
# The most seconds that the client waits for an answer.
CLIENT_SECONDS = PAUSE_WAIT_SECONDS + 30.0
_MAX_LINE = 1024


def socket_path(env: dict[str, str] | None = None) -> Path:
    """The path of the control socket: ``HAGENT_CONTROL_SOCKET`` or the
    default in ``/run``."""
    env = dict(os.environ) if env is None else env
    return Path(env.get(SOCKET_ENV, DEFAULT_SOCKET))


class BackupComponent:
    """Serve the control socket. List it early in ``default_components``,
    so that it stops late: its stop ends a pause."""

    name = "backup"

    def __init__(
        self,
        path: Path | None = None,
        gate: WriteGate = GIT_WRITES,
        *,
        max_pause: float = PAUSE_MAX_SECONDS,
    ) -> None:
        self._path = path
        self._gate = gate
        self._max_pause = max_pause
        self._server: asyncio.Server | None = None
        self._expiry: asyncio.Task[None] | None = None
        self._bound: Path | None = None
        self._databases: list[Path] = []

    async def start(self, ctx: AppContext) -> None:
        """Listen on the control socket. A failure only disables hot pauses."""
        self._databases = database_files(ctx.config)
        path = self._path or socket_path()
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.unlink(missing_ok=True)
            self._server = await asyncio.start_unix_server(self._serve, path=str(path))
            path.chmod(0o600)
        except OSError as err:
            _LOG.warning(
                "no backup control socket at %s (%s): a hot backup cannot "
                "pause the git writes",
                path,
                err,
            )
            return
        self._bound = path

    async def stop(self) -> None:
        """Close the socket and end a pause."""
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._server.wait_closed(), 1.0)
            self._server = None
        if self._bound is not None:
            self._bound.unlink(missing_ok=True)
            self._bound = None
        self._resume()

    async def command(self, name: str) -> dict[str, Any]:
        """Run one command of the protocol and return its answer."""
        if name == "pause":
            try:
                await self._gate.pause(PAUSE_WAIT_SECONDS)
            except PauseTimeoutError as err:
                return {"ok": False, "error": str(err)}
            if self._expiry is not None:
                self._expiry.cancel()
            self._expiry = asyncio.create_task(self._expire())
            _LOG.info("a backup paused the git writes")
            return {"ok": True}
        if name == "resume":
            was = self._gate.paused
            self._resume()
            if was:
                _LOG.info("the backup is over; the git writes run again")
            return {"ok": True}
        return {"ok": False, "error": f"unknown command {name[:40]!r}"}

    def _resume(self) -> None:
        if self._expiry is not None and self._expiry is not asyncio.current_task():
            self._expiry.cancel()
        self._expiry = None
        self._gate.resume()

    async def _expire(self) -> None:
        await asyncio.sleep(self._max_pause)
        _LOG.warning(
            "the backup pause took longer than %.0f s; the git writes run again",
            self._max_pause,
        )
        self._resume()
        await asyncio.to_thread(remove_snapshots, self._databases)

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            line = await reader.readline()
            answer = await self.command(
                line[:_MAX_LINE].decode(errors="replace").strip()
            )
            writer.write(json.dumps(answer).encode() + b"\n")
            await writer.drain()
        except OSError, asyncio.IncompleteReadError:
            pass
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()


async def send(
    path: Path, name: str, seconds: float = CLIENT_SECONDS
) -> dict[str, Any] | None:
    """Send one command to the app. Return its answer, or ``None`` if no
    app listens on ``path`` (the app does not run)."""
    try:
        reader, writer = await asyncio.open_unix_connection(str(path))
    except FileNotFoundError, ConnectionRefusedError:
        return None
    try:
        writer.write(name.encode() + b"\n")
        await writer.drain()
        async with asyncio.timeout(seconds):
            line = await reader.readline()
    finally:
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()
    if not line:
        return {"ok": False, "error": "the app closed the control socket"}
    answer: dict[str, Any] = json.loads(line)
    return answer
