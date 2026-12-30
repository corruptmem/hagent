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

The command imports only small modules, because it also runs on a loaded computer.
"""

from __future__ import annotations

import os
import socket
import sys

HEALTH_PATH = "/api/health"
# ``DEFAULT_PORT`` of ``config.py``, without its imports.
_PORT = 8099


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
        return True, "hagent starts or stops: it does not listen"
    return True, answer.partition(b"\r\n")[0].decode("latin-1")


def main() -> int:
    """Print the result. Return the exit status."""
    healthy, text = check(int(os.environ.get("HAGENT_PORT", _PORT)), float(sys.argv[1]))
    print(text)
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
