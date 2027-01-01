"""The program ``agent-cli``: one process for one session."""

from __future__ import annotations

import asyncio
import contextlib
import faulthandler
import logging
import os
import signal
import sys
import warnings
from collections.abc import Sequence
from dataclasses import replace

from agent_cli import context, telemetry
from agent_cli.alive import Alive, take
from agent_cli.app import FAILED, REFUSED, WORKED, run
from agent_cli.args import Options, parse
from agent_cli.channel import Channel
from agent_cli.journal import JournalFormatter, SafeFormatter
from agent_cli.models import build_model, model_client
from agent_cli.options import TemplateSettings
from agent_cli.status import Source, of_stdin
from agent_cli.store import DEFAULT_INBOX, StoreError
from agent_cli.terminal import Front, InputError, lines_of, whole_prompt


async def _serve(options: Options, alive: Alive | None) -> int:
    signs = None if alive is None else asyncio.create_task(alive.run())
    try:
        return await _work(options)
    finally:
        if signs is not None:
            signs.cancel()


async def _work(options: Options) -> int:
    refresh_settings = TemplateSettings(os.environ)
    settings = refresh_settings()
    lines = status = None
    if options.prompt == "-":
        options = await asyncio.to_thread(_prompt_of_stdin, options)
    elif not options.one:
        source: Source = sys.stdin.buffer
        if not options.no_tty:
            status, source = await asyncio.to_thread(of_stdin)
        lines = lines_of(source)
    front = Front(sys.stdout, json_lines=options.json, terminal=sys.stdout.isatty())
    async with model_client() as http:
        task = asyncio.create_task(
            run(
                options,
                settings,
                Channel(),
                lambda key: build_model(key, settings, http),
                front,
                refresh_settings=refresh_settings,
                lines=lines,
                traceparent=os.environ.get("TRACEPARENT"),
                status=status,
            )
        )
        loop = asyncio.get_running_loop()
        for name in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            # SIGHUP: the terminal closed. ``nohup`` ignores it, and that must stay.
            if signal.getsignal(name) is not signal.SIG_IGN:
                loop.add_signal_handler(name, task.cancel)
        try:
            return await task
        except asyncio.CancelledError:
            # The one turn did not end.
            return FAILED if options.one else WORKED
        finally:
            if status is not None:
                status.close()


def _prompt_of_stdin(options: Options) -> Options:
    return replace(options, prompt=whole_prompt())


def _log(options: Options) -> None:
    handler = logging.StreamHandler()
    if options.inbox == DEFAULT_INBOX and not sys.stderr.isatty():
        handler.setFormatter(JournalFormatter("%(levelname)s %(name)s: %(message)s"))
        logging.basicConfig(level=logging.INFO, handlers=[handler])
    else:
        # stderr belongs to the person or the program that started this session. They
        # can do nothing about the warning of a library, for example about an old model.
        warnings.simplefilter("ignore")
        handler.setFormatter(SafeFormatter("agent-cli: %(message)s"))
        logging.basicConfig(level=logging.WARNING, handlers=[handler])
    # httpx2 logs one line for each call, also for each long poll.
    logging.getLogger("httpx2").setLevel(logging.WARNING)


def main(argv: Sequence[str] | None = None) -> None:
    # First, before this program can start another one.
    alive = take(os.environ)
    words = sys.argv[1:] if argv is None else argv
    if words[:1] == ["context"]:
        sys.exit(context.main(words[1:]))
    options = parse(words)
    # After a crash, the journal has the place in the code, and no text of a turn. The
    # parent asks for it with SIGUSR1 when this program hangs.
    with contextlib.suppress(OSError, ValueError):
        faulthandler.enable()
        faulthandler.register(signal.SIGUSR1)
    _log(options)
    provider = telemetry.start()
    code = FAILED
    loop = asyncio.new_event_loop()
    try:
        code = loop.run_until_complete(_serve(options, alive))
    except (StoreError, InputError) as err:
        print(f"agent-cli: {err}", file=sys.stderr)
        code = REFUSED
    except Exception:
        logging.getLogger("agent_cli").exception("the agent stopped")
    provider.shutdown()
    # Not stdout: it has everything, or its reader can block the flush for ever.
    with contextlib.suppress(OSError):
        sys.stderr.flush()
    # A thread can still wait up to 60 s in the long poll. A normal exit joins
    # it, and the stop of the machine would wait too.
    os._exit(code)


if __name__ == "__main__":
    main()
