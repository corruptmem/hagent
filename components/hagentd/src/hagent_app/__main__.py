"""Start the hagent app: ``python -m hagent_app``.

The app stops cleanly on SIGTERM (s6-overlay sends it when the container
stops) and on SIGINT. A stop signal also starts a watchdog (TASK-135): if
the process still runs ``EXIT_SECONDS`` later, the watchdog ends it. The
exit code is 0 when the app stop finished, and 1 when it did not.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import os
import signal
import sys
import threading
import time

from hagent_app.app import STOP_SECONDS, App, AppContext
from hagent_app.config import ConfigError, load_config
from hagent_app.logredact import redact_logs, scrub_environment
from hagent_app.storage.migrate import NewerDatabaseError
from hagent_app.storage.modes import set_umask

_LOG = logging.getLogger("hagent_app")

# The watchdog ends the process this many seconds after the stop signal.
# It leaves the app stop its full budget. s6-rc waits for the service with
# no limit, so the watchdog is the bound of the app, and ``StopTimeout`` of
# ``deploy/standalone/hagent.container`` is the bound of the container.
EXIT_SECONDS = STOP_SECONDS + 5.0


class _Watchdog:
    """End the process if it does not exit in time after a stop signal.

    A thread that does not end (for example a blocked ``to_thread`` call)
    keeps the interpreter alive after ``asyncio.run`` returns. Without the
    watchdog, Podman kills the container (exit code 137).
    """

    def __init__(self, seconds: float = EXIT_SECONDS) -> None:
        self._seconds = seconds
        self._timer: threading.Timer | None = None
        self.stopped = False

    def arm(self) -> None:
        if self._timer is None:
            self._timer = threading.Timer(self._seconds, self._fire)
            self._timer.daemon = True
            self._timer.start()

    def _fire(self) -> None:
        code = 0 if self.stopped else 1
        _LOG.warning(
            "hagent did not exit %.0f s after the stop signal; exit now (%d)",
            self._seconds,
            code,
        )
        logging.shutdown()
        os._exit(code)


_WATCHDOG = _Watchdog()

# The switch interval of CPython: a thread that holds the interpreter lock
# gives it to a waiting thread after this time (default 5 ms). A thread that
# parses a large body (for example a JSON trace) then delays the event loop
# less. TASK-234 measured with scripts/loop_stops.py (5 runs each, median):
# p99 of the loop lag 41 -> 20 ms with 8 MiB JSON traces, 53 -> 17 ms with
# HA calls of 99,000 values. The longest lag did not change. The app served
# the same number of calls and used the same CPU time, but the app was busy
# all the time in these phases, so a small cost of more lock changes can hide.
SWITCH_INTERVAL_SECONDS = 0.001


def settle_heap() -> None:
    """Free the garbage cycles, then freeze each object that lives now.

    ``gc.collect`` must run first: a frozen garbage cycle stays until the
    end of the process.
    """
    gc.collect()
    gc.freeze()


async def freeze_start_heap(ctx: AppContext, stop: asyncio.Event) -> None:
    """Move the objects of the start out of each later garbage collection.

    The imports, the state cache and the registries make about 500,000
    objects that live to the end. Without the freeze, a collection of the
    old objects stops the event loop for about 120 ms. TASK-234 measured
    with scripts/loop_stops.py (5 runs each, median): the longest loop lag
    130 -> 19 ms under normal load, 173 -> 64 ms with HA calls of 99,000
    values. The CPU time and the RSS did not change beyond the spread.

    ``_main`` freezes the objects of the imports before the app starts. This
    second freeze waits for the first states of HA (or for the stop signal),
    so that the state cache is in it. The app serves users by then, and the
    collection stops the loop. It visits only the objects that the start
    made after the first freeze, so the stop is short (TASK-284).

    Reference counting still frees a frozen object. Only a frozen object
    that later becomes part of a garbage cycle stays until the end. A probe
    with 10 and 20 HA restarts and registry reloads found the same 36 kept
    objects: the garbage does not grow with each event.
    """
    ready = asyncio.ensure_future(ctx.states.wait_ready())
    stopped = asyncio.ensure_future(stop.wait())
    try:
        await asyncio.wait({ready, stopped}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        ready.cancel()
        stopped.cancel()
    if stop.is_set():
        return
    settle_heap()
    # No count here: ``gc.get_freeze_count`` visits each frozen object, so it
    # stopped the loop for 50 to 150 ms (TASK-284).
    _LOG.info("froze the objects of the start")


async def _main() -> None:
    config = load_config()
    # The HA token never reaches the log or a child process.
    redact_logs([config.ha_token])
    scrub_environment(os.environ)
    logging.getLogger().setLevel(config.log_level)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    app = App(config)

    def on_signal() -> None:
        _WATCHDOG.arm()
        if app.stop_requested_at is None:
            # The stop budget counts from the signal, also when the signal
            # comes during the start.
            app.stop_requested_at = time.monotonic()
        stop.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, on_signal)
    # ``App`` loaded the modules of all components. No request waits and the
    # stall watch does not run yet, so this long collection (300 ms to 1 s)
    # disturbs nobody. A collection after the start would show as a stall in
    # the status of the app (TASK-284). It comes after the signal handlers: a
    # stop signal in this time must end the app in the usual way.
    settle_heap()
    await app.run(stop, after_start=freeze_start_heap)
    _WATCHDOG.stopped = True


def main() -> int:
    """Run the app until a stop signal. Return the exit status."""
    sys.setswitchinterval(SWITCH_INTERVAL_SECONDS)
    # Each new file is private to the app user (review-36 M2).
    set_umask()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        asyncio.run(_main())
    except ConfigError as err:
        _LOG.error("configuration error: %s", err)
        return 2
    except NewerDatabaseError as err:
        _LOG.error("the app did not start: %s", err)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
