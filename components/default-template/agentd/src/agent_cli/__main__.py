"""The program ``agent-cli``: one process for one session."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import warnings
from collections.abc import Sequence
from dataclasses import replace

from agent_cli import telemetry
from agent_cli.app import FAILED, REFUSED, WORKED, run
from agent_cli.args import Options, parse
from agent_cli.channel import Channel
from agent_cli.models import build_model, model_client
from agent_cli.settings import Settings
from agent_cli.store import DEFAULT_INBOX, StoreError
from agent_cli.terminal import Front, lines_of


class JournalFormatter(logging.Formatter):
    """Puts the level of the journal before each line (``<3>`` is an error).
    Without it, systemd gives each line of the output the level "info", and
    the log panel of hagent cannot find the errors. systemd
    takes the prefix out of the text."""

    def format(self, record: logging.LogRecord) -> str:
        if record.levelno >= logging.ERROR:
            level = 3
        elif record.levelno >= logging.WARNING:
            level = 4
        else:
            level = 6 if record.levelno >= logging.INFO else 7
        # A traceback has more than one line. Each line is an entry.
        lines = super().format(record).split("\n")
        return "\n".join(f"<{level}>{line}" for line in lines)


async def _serve(options: Options) -> int:
    settings = Settings.from_env(os.environ)
    lines = None
    if options.prompt == "-":
        options = await asyncio.to_thread(_prompt_of_stdin, options)
    elif not options.one:
        lines = lines_of()
    front = Front(sys.stdout, json_lines=options.json, terminal=sys.stdout.isatty())
    async with model_client() as http:
        task = asyncio.create_task(
            run(
                options,
                settings,
                Channel(),
                lambda key: build_model(key, settings, http),
                front,
                lines=lines,
                traceparent=os.environ.get("TRACEPARENT"),
            )
        )
        loop = asyncio.get_running_loop()
        for name in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(name, task.cancel)
        try:
            return await task
        except asyncio.CancelledError:
            # The one turn did not end.
            return FAILED if options.one else WORKED


def _prompt_of_stdin(options: Options) -> Options:
    text = sys.stdin.read()
    if not text.strip():
        msg = "stdin has no prompt"
        raise StoreError(msg)
    return replace(options, prompt=text)


def _log(options: Options) -> None:
    handler = logging.StreamHandler()
    if options.inbox == DEFAULT_INBOX and not sys.stderr.isatty():
        handler.setFormatter(JournalFormatter("%(levelname)s %(name)s: %(message)s"))
        logging.basicConfig(level=logging.INFO, handlers=[handler])
    else:
        # stderr belongs to the person or the program that started this session. They
        # can do nothing about the warning of a library, for example about an old model.
        warnings.simplefilter("ignore")
        handler.setFormatter(logging.Formatter("agent-cli: %(message)s"))
        logging.basicConfig(level=logging.WARNING, handlers=[handler])
    # httpx2 logs one line for each call, also for each long poll.
    logging.getLogger("httpx2").setLevel(logging.WARNING)


def main(argv: Sequence[str] | None = None) -> None:
    options = parse(sys.argv[1:] if argv is None else argv)
    _log(options)
    provider = telemetry.start()
    code = FAILED
    loop = asyncio.new_event_loop()
    try:
        code = loop.run_until_complete(_serve(options))
    except StoreError as err:
        print(f"agent-cli: {err}", file=sys.stderr)
        code = REFUSED
    except Exception:
        logging.getLogger("agent_cli").exception("the agent stopped")
    provider.shutdown()
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except OSError:
        code = code or FAILED
    # A thread can still wait up to 60 s in the long poll. A normal exit joins
    # it, and the stop of the machine would wait too.
    os._exit(code)


if __name__ == "__main__":
    main()
