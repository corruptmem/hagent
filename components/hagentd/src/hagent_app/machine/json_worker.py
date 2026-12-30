"""The worker for the large JSON bodies of the model calls (TASK-210.35).

Python holds the interpreter lock for the parse or the dump of one string. In
a thread of the app, a string of 31 MiB stops the event loop. So the worker is
a sub-interpreter with its own lock (``json_body`` explains the term). It
shares the process and its memory.

The app owns each buffer. The worker gets a ``memoryview`` of the body and one
of an empty output buffer, so no large object goes through the lock of the app.
The worker releases both views before it answers. The app never has a view of
memory of the worker, so the worker can close at any time.

The worker does one step at a time. A caller that stops to wait (a cancel or a
timeout) waits until the running step ends: the step still uses the buffers.

A Python error in the worker, also a ``MemoryError``, fails only its request.
The next request gets a new interpreter. A crash in C code stops the app.

When the interpreter does not start, the steps run on the same thread in the
interpreter of the app. The calls then work, but a large string stops the event
loop. The worker does not try the start again until the app starts again.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import mmap
from collections.abc import Callable
from concurrent import interpreters
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from hagent_app import json_body
from hagent_app.json_body import BodyRefusedError, Changes, Content, Fields
from hagent_app.json_media import Family, Media
from hagent_app.json_text import Raw

_LOG = logging.getLogger(__name__)

type _Step = Callable[..., tuple[Any, ...]]


class JsonWorkerError(Exception):
    """A step failed in the worker. It is no fault of the body."""


class JsonWorker:
    """One sub-interpreter on one thread. It starts with the first body."""

    def __init__(self) -> None:
        self._thread: ThreadPoolExecutor | None = None
        self._interpreter: interpreters.Interpreter | None = None
        # True after a failed start: the steps run in the app.
        self._in_app = False

    async def read(self, raw: Raw, family: Family) -> WorkerBody:
        """Parse ``raw`` in the worker. The caller has the turn of the app
        (``bodies.Bodies.turn``), drops the body at the end and does not change
        ``raw``. Raise ``BodyRefusedError`` or ``JsonWorkerError``."""
        try:
            values = await self.run(json_body.read, memoryview(raw), family)
        except asyncio.CancelledError:
            await self.drop()
            raise
        return WorkerBody(self, len(raw), Fields(*values))

    async def drop(self) -> None:
        """Drop the parsed body. An error of the worker goes only to the log
        (``_run``): the caller can have an error of its own. With no
        interpreter, for example after ``close``, no body exists."""
        if self._thread and (self._interpreter or self._in_app):
            with contextlib.suppress(JsonWorkerError):
                await self.run(json_body.drop)

    async def run(self, step: _Step, *args: Any) -> tuple[Any, ...]:
        """The values of one step."""
        if self._thread is None:
            self._thread = ThreadPoolExecutor(1, "json-worker")
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(self._thread, self._run, step, args)
        del args
        try:
            # Not ``shield``: after a cancel, it logs an error of the step.
            try:
                await asyncio.wait([future])
            except asyncio.CancelledError:
                while not future.done():
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.wait([future])
                future.exception()  # nobody else reads it
                raise
            found = future.result()
        finally:
            # The error of the future refers to this frame. Without the cycle,
            # the buffers go at once and not with the next collection.
            del future
        if found[0] == json_body.REFUSED:
            raise BodyRefusedError(found[1])
        return found[1:]

    def _run(self, step: _Step, args: tuple[Any, ...]) -> tuple[Any, ...]:
        """Runs on the thread of the worker."""
        if self._interpreter is None and not self._in_app:
            self._start()
        try:
            if self._interpreter is None:
                found = step(*args)
            else:
                found = self._interpreter.call(step, *args)
        except Exception as err:
            found = (json_body.FAULT, f"{type(err).__name__}: {err}"[:500])
        # With no memory for the answer, ``call`` returns ``None``.
        if isinstance(found, tuple) and found[0] != json_body.FAULT:
            return found
        self._close()
        cause = found[1] if isinstance(found, tuple) else "no answer"
        _LOG.warning("a step of the JSON worker failed: %s", cause)
        msg = f"the JSON worker failed: {cause}"
        raise JsonWorkerError(msg)

    def _start(self) -> None:
        """Runs on the thread of the worker. The first call imports the module
        of the steps, so it is a part of the start."""
        try:
            self._interpreter = interpreters.create()
            found = self._interpreter.call(json_body.drop)
            cause = "" if found == (json_body.OK,) else "no answer"
        except Exception as err:
            cause = f"{type(err).__name__}: {err}"[:500]
        if cause:
            self._close()
            self._in_app = True
            _LOG.warning(
                "the JSON worker did not start: %s. Large model calls can delay "
                "the events until the app starts again",
                cause,
            )

    def _close(self) -> None:
        """Runs on the thread of the worker."""
        interpreter, self._interpreter = self._interpreter, None
        if self._in_app:
            json_body.drop()
        if interpreter is not None:
            try:
                interpreter.close()
            except interpreters.InterpreterError as err:
                _LOG.warning("the JSON worker keeps its memory: no close: %s", err)

    async def close(self) -> None:
        """End the interpreter after the running step. A later body starts a
        new one."""
        thread, self._thread = self._thread, None
        if thread is not None:
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(thread, self._close)
            thread.shutdown(wait=False)


class WorkerBody:
    """A parsed body in the worker (``json_body.ModelBody``)."""

    def __init__(self, worker: JsonWorker, size: int, fields: Fields) -> None:
        self._worker = worker
        self._size = size
        self._in_worker = True
        self.fields = fields

    async def write(self, changes: Changes, *, keep: bool = False) -> Content:
        # The kernel gives a page only when the worker writes to it. So the
        # unused end of the buffer needs no memory, and no page fault happens
        # under the lock of the app.
        size = json_body.max_size(self._size, self.fields.values, changes)
        out = memoryview(mmap.mmap(-1, size))
        self._in_worker = keep
        size, ascii_size, attachments = await self._worker.run(
            json_body.write,
            out[:],  # the step releases its view, also in the app
            changes.model,
            dict(changes.force),
            dict(changes.default),
            changes.marks,
            keep,
            changes.family,
            changes.usage,
            changes.searches,
        )
        return Content(out[:size].toreadonly(), ascii_size, Media(*attachments))

    async def drop(self) -> None:
        if self._in_worker:
            self._in_worker = False
            await self._worker.drop()
