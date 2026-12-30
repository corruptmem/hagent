"""The control socket of the app for the export (TASK-135, TASK-209.3).

The export (``python -m hagent_app.backup export``) runs in the app
container as a separate process, so it reaches the running app through a
Unix socket: the **control socket**. Only processes in the container can
open it (its folder is ``/run``), and only the root user can connect (mode
0600). It is not an HTTP route: each computer that can open the UI could
then pause the app.

Protocol: the client sends one line with one command and reads one JSON
line back: ``{"ok": true}`` or ``{"ok": false, "error": "..."}``.

- ``pause``: pause the git write commands (``hagent_app.backup.gate``) and
  wait until no write command runs. The pause ends with ``resume``, with
  the app stop, or after ``PAUSE_MAX_SECONDS`` (an export that ends
  without ``resume`` does not stop the git writes for good).
- ``resume``: end the pause.
- ``check`` with a space and a JSON object (``hagent_app.backup.identity``): does the
  app use this database.
- Another area of the app can add a command in ``handlers``. Its line is the
  command, a space and a JSON object. ``maintenance`` (TASK-288,
  ``hagent_app.maintenance.control``) is such a command.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hagent_app.backup import identity
from hagent_app.backup.gate import GIT_WRITES, PauseTimeoutError, WriteGate

if TYPE_CHECKING:
    from hagent_app.app import AppContext

_LOG = logging.getLogger(__name__)

# Runs a command of another area with its argument, and gives the answer.
type Handler = Callable[[str], Awaitable[dict[str, Any]]]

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
_MAX_LINE = 16 * 1024
# The largest answer that the client reads.
MAX_ANSWER = 32 * 1024 * 1024
_CHUNK = 64 * 1024


def socket_path(env: dict[str, str] | None = None) -> Path:
    """The path of the control socket: ``HAGENT_CONTROL_SOCKET`` or the
    default in ``/run``."""
    env = dict(os.environ) if env is None else env
    return Path(env.get(SOCKET_ENV, DEFAULT_SOCKET))


class AnswerTooLargeError(Exception):
    """The app answers, but the answer is too large."""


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
        self._ctx: AppContext | None = None
        # The commands of other areas: the name and what gets its argument.
        self.handlers: dict[str, Handler] = {}

    async def start(self, ctx: AppContext) -> None:
        """Listen on the control socket. A failure only disables the pause."""
        path = self._path or socket_path()
        self._ctx = ctx
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.unlink(missing_ok=True)
            self._server = await asyncio.start_unix_server(self._serve, path=str(path))
            path.chmod(0o600)
        except OSError as err:
            _LOG.warning(
                "no control socket at %s (%s): an export cannot pause the git writes,"
                " and the host cannot plan a shutdown",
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
            _LOG.info("an export paused the git writes")
            return {"ok": True}
        if name == "resume":
            was = self._gate.paused
            self._resume()
            if was:
                _LOG.info("the export is over; the git writes run again")
            return {"ok": True}
        word, _, argument = name.partition(" ")
        if word == "check":
            return await self._check(argument)
        if word in self.handlers:
            return await self.handlers[word](argument)
        return {"ok": False, "error": f"unknown command {name[:40]!r}"}

    async def _check(self, argument: str) -> dict[str, Any]:
        try:
            claim = json.loads(argument)
        except ValueError:
            return {"ok": False, "error": "a bad command"}
        assert self._ctx is not None  # noqa: S101 - set at start
        if (error := await identity.refusal(self._ctx.db, claim)) is not None:
            return {"ok": False, "error": error}
        return {"ok": True}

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
            "the pause took longer than %.0f s; the git writes run again",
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
            # The app closes the connection after its answer. An answer has no small
            # limit: the state of the maintenance mode has a note of each agent.
            line = bytearray()
            while part := await reader.read(_CHUNK):
                line += part
                if len(line) > MAX_ANSWER:
                    msg = f"the answer of the app has more than {MAX_ANSWER} bytes"
                    raise AnswerTooLargeError(msg)
    finally:
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()
    if not line:
        return {"ok": False, "error": "the app closed the control socket"}
    answer: dict[str, Any] = json.loads(line)
    return answer
