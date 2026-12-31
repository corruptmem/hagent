"""One process of ``agent-cli``: it opens the session, takes the prompts and the items,
and ends with an exit code."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from pathlib import Path

from pydantic_ai.models import Model

from agent_cli.args import STDOUT, Options
from agent_cli.channel import Channel
from agent_cli.controls import Controls
from agent_cli.record import READER_SECONDS
from agent_cli.settings import Settings
from agent_cli.spending import set_limit
from agent_cli.status import Status
from agent_cli.store import DEFAULT_INBOX, InboxFiles, Session, Store, StoreError
from agent_cli.template import choices
from agent_cli.terminal import Front, InputError, Prompt, Stop, parse_line
from agent_cli.turns import Turns
from agent_cli.worker import Worker

log = logging.getLogger(__name__)

WORKED, FAILED, REFUSED = 0, 1, 2
# At the end: the time of the reader of stdout for the last events.
CLOSE_SECONDS = 5.0
# The lines for stdout that can wait while a wrong line of stdin adds one more.
MAX_UNREAD = 100
# The time between two looks at the settings that the operator chose.
SETTINGS_SECONDS = 5.0

Lines = AsyncIterator[str | InputError]


def open_session(store: Store, options: Options) -> Session:
    if options.resume is not None:
        session = store.existing(options.resume)
    elif options.open is not None:
        session = store.session(options.open)
    elif options.ephemeral:
        session = store.ephemeral(options.fork)
    else:
        session = store.new(options.new, options.fork)
    if options.max_cost is not None:
        try:
            set_limit(session, options.max_cost)
        except StoreError:
            session.close()
            raise
    return session


def settings_for(settings: Settings, options: Options) -> Settings:
    """``settings`` with the values of the command."""
    return replace(
        settings,
        instructions=options.instructions,
        model=options.model or settings.model,
        effort=options.effort or settings.effort,
        turn_seconds=options.max_time or settings.turn_seconds,
        invocation_seconds=options.max_time,
        max_requests=options.max_requests or settings.max_requests,
    )


async def run(  # noqa: PLR0913 - the parts of the process
    options: Options,
    settings: Settings,
    channel: Channel,
    models: Callable[[str], Model],
    front: Front,
    *,
    lines: Lines | None = None,
    traceparent: str | None = None,
    status: Status | None = None,
) -> int:
    """Run the agent to its end. ``lines`` are the lines of stdin, and ``status`` is the
    one of the terminal. Raise ``StoreError`` for a session or an inbox that this
    process cannot use."""
    store = Store(settings.state)
    session = open_session(store, options)
    named = options.new or options.resume or options.open
    if not (named or options.json or session.ephemeral):
        front.note(f"the session is {session.name}")
    try:
        if options.inbox is not None:
            inbox = store.inbox(options.inbox)
        else:
            inbox = InboxFiles(session.folder / "no-inbox")
        try:
            front.event(
                {
                    "type": "session",
                    "name": session.name,
                    "folder": str(session.folder),
                    "ephemeral": session.ephemeral,
                }
            )
            own = settings_for(settings, options)
            turns = Turns(
                own,
                channel,
                models,
                session,
                inbox,
                front=front,
                default_reply=options.default_reply,
            )
            worker = Worker(
                channel,
                turns,
                inbox if options.inbox else None,
                one=options.one,
                status=status,
                # Only the agent of the operator has the message box.
                controls=Controls(channel, own)
                if options.inbox == DEFAULT_INBOX and not options.one
                else None,
            )
            return await _serve(
                worker,
                turns,
                options,
                front,
                settings.metadata,
                lines=lines,
                traceparent=traceparent,
            )
        finally:
            await front.drain(CLOSE_SECONDS)
            inbox.close()
    finally:
        await asyncio.to_thread(session.close)


async def _serve(  # noqa: PLR0913 - the parts of the process
    worker: Worker,
    turns: Turns,
    options: Options,
    front: Front,
    metadata: Path,
    *,
    lines: Lines | None,
    traceparent: str | None,
) -> int:
    if options.prompt is not None:
        worker.prompt(options.prompt, traceparent)
    if options.one or lines is None:
        worker.no_more_prompts()
        feed = None
    else:
        feed = asyncio.create_task(_feed(worker, front, lines, traceparent))
    work = asyncio.create_task(worker.run())
    if options.default_reply == STDOUT:
        # Without a reader, no answer can arrive any more.
        loop = asyncio.get_running_loop()

        def gone() -> None:
            # The call comes from a thread, and the loop can be at its end.
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(worker.done.set)

        front.watch(gone)
    done = asyncio.create_task(worker.done.wait())
    tasks = [t for t in (feed, work, done) if t is not None]
    if options.inbox == DEFAULT_INBOX:
        # ``agentd`` starts the main session again, with the new settings.
        tasks.append(asyncio.create_task(_end_for_new_settings(metadata, worker)))
    try:
        await asyncio.wait((work, done), return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
    if front.gone and options.default_reply == STDOUT:
        return FAILED
    return FAILED if options.one and turns.failure is not None else WORKED


async def _end_for_new_settings(metadata: Path, worker: Worker) -> None:
    """End the program between two turns when the operator chose other settings. The
    skills need no new start: each run reads them."""
    first = await asyncio.to_thread(choices, metadata)
    before = first
    while True:
        await asyncio.sleep(SETTINGS_SECONDS)
        now = await asyncio.to_thread(choices, metadata)
        # Two looks: the app can replace its files at the moment of one.
        if now.settings == before.settings != first.settings and worker.idle:
            log.info("the operator chose other settings: the program starts again")
            worker.done.set()
            return
        before = now


async def _feed(
    worker: Worker, front: Front, lines: Lines, traceparent: str | None
) -> None:
    """Give the lines to the worker. After a failure, the session ends as after the
    last line."""
    try:
        async for line in lines:
            try:
                if isinstance(line, InputError):
                    raise line
                found = parse_line(line, json_lines=front.json_lines)
            except InputError as err:
                if front.json_lines:
                    front.event({"type": "error", "reason": str(err)})
                    # The next line can be a stop, so do not wait for each of them.
                    if front.unread > MAX_UNREAD:
                        await front.drain(READER_SECONDS)
                else:
                    front.note(str(err))
                continue
            if isinstance(found, Prompt):
                await worker.room_for_prompt()
                worker.prompt(found.text, traceparent)
            elif isinstance(found, Stop):
                worker.stop_running()
    finally:
        worker.no_more_prompts()
