"""The health command of the image: ``python -m hagent_app.health <seconds>``.

Podman runs it each minute (``HEALTHCHECK`` in ``deploy/standalone/Dockerfile``).
After a few failures in a row, Podman ends the container
(``HealthOnFailure=kill`` in ``hagent.container``), and systemd starts it again. So
the command fails only when a restart helps: the app holds its port, but its event
loop does not answer in ``seconds``.

- The kernel accepts a connection also when the event loop is blocked. So the command
  sends a request and waits for the answer of the loop.
- Any answer is good. The loop ran, and a restart does not repair an error.
- A refused or a closed connection is no failure. The app opens its port at the end of
  the start and closes it at the stop. So a slow start or a long migration never ends
  in a restart. s6 and systemd start an app that ended.

The app can get its port from ``options.json`` or from ``HAGENT_PORT``, and it reads
them only at its start. So the server writes the port that it holds to the file that
``HAGENT_PORT_FILE`` names (``publish_port``), and the command reads this file. The
image sets the variable. No file: the app did not listen yet.

The command imports only small modules, because it also runs on a loaded computer.
"""

from __future__ import annotations

import logging
import os
import socket
import sys
from pathlib import Path

_LOG = logging.getLogger(__name__)

HEALTH_PATH = "/api/health"
PORT_FILE_VARIABLE = "HAGENT_PORT_FILE"
_CLOSED = "hagent starts or stops: it does not listen"


def publish_port(port: int) -> None:
    """Write the port of the server for the command. Outside the image, the variable
    is not set and this does nothing. A fault does not stop the app: it then runs
    without the health check."""
    name = os.environ.get(PORT_FILE_VARIABLE)
    if not name:
        return
    file = Path(name)
    part = file.with_name(f"{file.name}.new")
    try:
        part.write_text(str(port), encoding="ascii")
        part.replace(file)
    except OSError:
        _LOG.exception("the health check does not work: cannot write %s", file)


def _published_port() -> int | None:
    name = os.environ.get(PORT_FILE_VARIABLE)
    if not name:
        return None
    try:
        return int(Path(name).read_text(encoding="ascii"))
    except FileNotFoundError:
        return None


def check(port: int, seconds: float) -> tuple[bool, str]:
    """Ask the app on ``port``. Return false when its event loop does not answer
    in ``seconds``, and a line for the health log of Podman."""
    request = f"GET {HEALTH_PATH} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n"
    try:
        with socket.create_connection(("127.0.0.1", port), seconds) as connection:
            connection.sendall(f"{request}\r\n".encode())
            answer = connection.recv(64)
    except TimeoutError:
        return False, f"the event loop of hagent did not answer in {seconds:g} s"
    except ConnectionError:
        answer = b""
    if not answer:
        return True, _CLOSED
    return True, answer.partition(b"\r\n")[0].decode("latin-1")


def main() -> int:
    """Print the result. Return the exit status."""
    port = _published_port()
    healthy, text = (True, _CLOSED) if port is None else check(port, float(sys.argv[1]))
    print(text)
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
