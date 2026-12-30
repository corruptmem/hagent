"""The process of the agent. The unit ``agentd.service`` starts it."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import sys

from agent_cli import telemetry
from agent_cli.channel import Channel
from agent_cli.models import build_model, model_client
from agent_cli.settings import Settings
from agent_cli.store import DEFAULT_INBOX, MAIN, Store
from agent_cli.turns import Turns
from agent_cli.worker import Worker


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


async def _serve() -> None:
    settings = Settings.from_env(os.environ)
    channel = Channel()
    store = Store(settings.state)
    session, inbox = store.session(MAIN), store.inbox(DEFAULT_INBOX)
    async with model_client() as http:
        turns = Turns(
            settings,
            channel,
            lambda key: build_model(key, settings, http),
            session,
            inbox,
        )
        task = asyncio.create_task(Worker(channel, turns, inbox.ended).run())
        loop = asyncio.get_running_loop()
        for name in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(name, task.cancel)
        with contextlib.suppress(asyncio.CancelledError):
            await task


def main() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JournalFormatter("%(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    # httpx2 logs one line for each call, also for each long poll.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    provider = telemetry.start()
    code = 1
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(_serve())
        code = 0
    except Exception:
        logging.getLogger("agent_cli").exception("the agent stopped")
    provider.shutdown()
    sys.stdout.flush()
    sys.stderr.flush()
    # A thread can still wait up to 60 s in the long poll. A normal exit joins
    # it, and the stop of the machine would wait too.
    os._exit(code)


if __name__ == "__main__":
    main()
