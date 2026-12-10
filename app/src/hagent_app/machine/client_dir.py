"""The ``/opt/hagent`` folder of each machine (design-machine section 3).

The app writes the files into the host source folder with an atomic
rename. Each machine mounts the folder read-only, so an update reaches
each machine without a restart (spike section 3).

- ``env``: the variables of section 3.3. They hold no secret.
- ``hagent``: a minimal program. It reads ``GET /self`` on the channel
  socket. The default image adds Python (TASK-210.8). TASK-210.8 and later
  tasks extend the program.
"""

from __future__ import annotations

import os
from pathlib import Path

from hagent_app import __version__

# Section 3.3. The key and token values are dummy values: the channel
# ignores them, and the identity comes from the socket.
ENV: tuple[tuple[str, str], ...] = (
    ("HAGENT_URL", "http://127.0.0.1:3180"),
    ("HAGENT_SOCKET", "/run/hagent/hagent.sock"),
    ("OPENAI_BASE_URL", "http://127.0.0.1:3180/llm/openai/v1"),
    ("OPENAI_API_KEY", "hagent"),
    ("ANTHROPIC_BASE_URL", "http://127.0.0.1:3180/llm/anthropic"),
    ("ANTHROPIC_API_KEY", "hagent"),
    ("HASS_SERVER", "http://127.0.0.1:3180/ha"),
    ("HA_URL", "http://127.0.0.1:3180/ha"),
    ("HASS_TOKEN", "hagent"),
    ("HA_TOKEN", "hagent"),
    ("HTTP_PROXY", "http://127.0.0.1:3128"),
    ("HTTPS_PROXY", "http://127.0.0.1:3128"),
    ("http_proxy", "http://127.0.0.1:3128"),
    ("https_proxy", "http://127.0.0.1:3128"),
    ("NO_PROXY", "127.0.0.1,localhost,::1"),
    ("no_proxy", "127.0.0.1,localhost,::1"),
    # The trace endpoint (TASK-210.18). The channel takes traces only.
    ("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "http://127.0.0.1:3180/otel/v1/traces"),
    ("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf"),
    ("OTEL_METRICS_EXPORTER", "none"),
    ("OTEL_LOGS_EXPORTER", "none"),
)

PROGRAM = '''#!/usr/bin/env python3
"""hagent: the program of a machine (app version {version}).

Usage: hagent self   print the facts of this agent (GET /self)
"""

import http.client
import socket
import sys

SOCKET = "/run/hagent/hagent.sock"


class _Conn(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(SOCKET)


def main(argv):
    if argv[1:] != ["self"]:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    conn = _Conn("hagent")
    conn.request("GET", "/self")
    response = conn.getresponse()
    sys.stdout.write(response.read().decode() + "\\n")
    return 0 if response.status == 200 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
'''


def env_text() -> str:
    """The text of ``/opt/hagent/env``."""
    return "".join(f"{name}={value}\n" for name, value in ENV)


def write_client_dir(folder: Path) -> None:
    """Write ``env`` and ``hagent`` into ``folder`` with an atomic rename."""
    folder.mkdir(mode=0o755, parents=True, exist_ok=True)
    _write(folder / "env", env_text(), 0o644)
    _write(folder / "hagent", PROGRAM.format(version=__version__), 0o755)


def _write(path: Path, text: str, mode: int) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text)
    os.chmod(tmp, mode)  # noqa: PTH101
    tmp.replace(path)
