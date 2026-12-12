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
  the app stop, or ``PAUSE_MAX_SECONDS`` after the start of the backup (a
  backup that never runs ``backup_post`` does not stop the agents for
  good). That last end keeps the snapshots: a slow copy can still read
  them. The next ``backup_pre`` replaces them, and ``backup_post`` or a
  later start removes them (``hagent_app.backup.snapshot``).
- ``resume``: end the pause.

An app that starts while the marker of a backup exists (the app stopped or
crashed during the backup, and the copy of ``/data`` can still run) starts
with the pause on. The pause ends with ``resume`` or at the same time
limit, counted from the marker.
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
from hagent_app.backup.snapshot import read_marker

if TYPE_CHECKING:
    from hagent_app.app import AppContext

_LOG = logging.getLogger(__name__)

DEFAULT_SOCKET = "/run/hagent/control.sock"
SOCKET_ENV = "HAGENT_CONTROL_SOCKET"
# The most seconds that a pause waits for the running write commands. A
# repack can take up to 120 s (``hagent_app.repos.git.REPACK_SECONDS``), and
# the rare squash of a brain repository up to 600 s
# (``hagent_app.repos.brain_repo.SQUASH_SECONDS``, TASK-228).
PAUSE_WAIT_SECONDS = 630.0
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

    async def start(self, ctx: AppContext) -> None:
        """Listen on the control socket. A failure only disables hot pauses."""
        marker = read_marker(ctx.config.data_dir)
        # A clock that went back (no real-time clock before NTP) gives a
        # negative age: clamp it, so the pause is never longer than
        # ``max_pause`` (TASK-135 re-review R3).
        age = max(0.0, marker.age()) if marker is not None else 0.0
        if marker is not None and age < self._max_pause:
            # This component starts first, so no write command runs yet.
            try:
                await self._gate.pause(0.0)
            except PauseTimeoutError:
                _LOG.warning("a git write runs at start; no backup pause")
            else:
                self._expire_in(self._max_pause - age)
                _LOG.warning(
                    "a backup started %.0f s ago and did not end; the git "
                    "writes wait for backup_post or %.0f s more",
                    age,
                    self._max_pause - age,
                )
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
            self._expire_in(self._max_pause)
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

    def _expire_in(self, seconds: float) -> None:
        if self._expiry is not None:
            self._expiry.cancel()
        self._expiry = asyncio.create_task(self._expire(seconds))

    async def _expire(self, seconds: float) -> None:
        await asyncio.sleep(max(0.0, seconds))
        _LOG.warning(
            "the backup pause took longer than %.0f s; the git writes run "
            "again, and the snapshots stay for the copy",
            self._max_pause,
        )
        self._resume()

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
