"""The process of ``hagent-agent.service``."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import sys

from hagent_agent import telemetry
from hagent_agent.models import build_model, model_client
from hagent_agent.settings import Settings
from hagent_agent.turns import Turns
from hagent_agent.worker import Worker
from hagent_machine import Channel


async def _serve() -> None:
    settings = Settings.from_env(os.environ)
    channel = Channel()
    async with model_client() as http:
        turns = Turns(settings, channel, lambda key: build_model(key, settings, http))
        task = asyncio.create_task(Worker(settings, channel, turns).run())
        loop = asyncio.get_running_loop()
        for name in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(name, task.cancel)
        with contextlib.suppress(asyncio.CancelledError):
            await task


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    # httpx2 logs one line for each call, also for each long poll.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    provider = telemetry.start()
    code = 1
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(_serve())
        code = 0
    except Exception:
        logging.getLogger("hagent_agent").exception("the agent stopped")
    provider.shutdown()
    sys.stdout.flush()
    sys.stderr.flush()
    # A thread can still wait up to 60 s in the long poll. A normal exit joins
    # it, and the stop of the machine would wait too.
    os._exit(code)


if __name__ == "__main__":
    main()
