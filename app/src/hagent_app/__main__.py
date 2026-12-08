"""Start the hagent app: ``python -m hagent_app``.

The app stops cleanly on SIGTERM (s6-overlay sends it when the container
stops) and on SIGINT. A stop signal also starts a watchdog (TASK-135): if
the process still runs ``EXIT_SECONDS`` later, the watchdog ends it. The
exit code is 0 when the app stop finished, and 1 when it did not.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import threading
import time

from hagent_app.app import STOP_SECONDS, App
from hagent_app.config import ConfigError, load_config
from hagent_app.logredact import redact_logs, scrub_environment
from hagent_app.storage.modes import set_umask

_LOG = logging.getLogger("hagent_app")

# The watchdog ends the process this many seconds after the stop signal.
# It leaves the app stop its full budget. s6-rc waits for the service with
# no limit, so the watchdog is the bound of the app, and the Supervisor
# ``timeout`` of ``config.yaml`` is the bound of the container.
EXIT_SECONDS = STOP_SECONDS + 5.0


class _Watchdog:
    """End the process if it does not exit in time after a stop signal.

    A thread that does not end (for example a blocked ``to_thread`` call)
    keeps the interpreter alive after ``asyncio.run`` returns. Without the
    watchdog, the Supervisor kills the container (exit code 137).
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
    await app.run(stop)
    _WATCHDOG.stopped = True


def main() -> int:
    """Run the app until a stop signal. Return the exit status."""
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
