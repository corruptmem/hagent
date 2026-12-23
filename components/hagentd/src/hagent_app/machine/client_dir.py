"""The files of the app below ``/hagent`` of each machine (design-machine
sections 3.2 and 3.3, TASK-256).

- ``/hagent/bin/``: the tools of the app. All machines share one host
  folder. The app writes it at each start as one set with the ``.data``
  symlink swap of ``metadata.write_set``, so a machine never sees half of
  an update. It holds hagent-cli (TASK-257) and a README.
- ``/hagent/run/env``: the variables of section 3.3. They hold no secret.
  The app writes the file into the host folder of ``/hagent/run`` of each
  machine with an atomic rename, before each create, start and restore.

Each machine mounts both folders read-only, so an update reaches each
machine without a restart.
"""

from __future__ import annotations

import contextlib
import logging
import os
import secrets
from collections.abc import Mapping
from pathlib import Path

from hagent_app import __version__
from hagent_app.machine.metadata import write_set

# Section 3.3. The key and token values are dummy values: the channel
# ignores them, and the identity comes from the socket.
ENV: tuple[tuple[str, str], ...] = (
    ("HAGENT_URL", "http://127.0.0.1:3180"),
    ("HAGENT_SOCKET", "/hagent/ipc/hagent.sock"),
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
ENV_FILE = "env"
SOCKET = dict(ENV)["HAGENT_SOCKET"]
# The socket of the layout before TASK-256.
OLD_SOCKET = "/run/hagent/hagent.sock"

CLI = "hagent-cli"
# The build output. `mise run cli-build` makes it in a source checkout. The
# app image has it at the same place (deploy/standalone/Dockerfile).
CLI_FILE = Path(__file__).resolve().parents[4] / CLI / "dist" / CLI

_LOG = logging.getLogger(__name__)

# The README of ``/hagent/bin``.
_BIN_README = """# /hagent/bin

hagent puts its tools for this machine here (app version {version}). The
folder is read-only. The app replaces it when the app starts.

"""
_CLI_README = """`/hagent/bin/hagent-cli` does everything that this machine can do
through hagent. Start with `/hagent/bin/hagent-cli help`.
"""
_NO_CLI_README = """This app has no hagent-cli. Use the channel at
http://127.0.0.1:3180 or the socket /hagent/ipc/hagent.sock. `GET /self` lists
the routes.
"""


def env_text(socket: str = SOCKET) -> str:
    """The text of ``/hagent/run/env``, with the channel socket ``socket``."""
    return "".join(
        f"{name}={socket if name == 'HAGENT_SOCKET' else value}\n"
        for name, value in ENV
    )


def write_env(folder: Path, socket: str = SOCKET) -> None:
    """Write ``env`` into ``folder`` (the host source of ``/hagent/run``)
    with an atomic rename. No write when the file is current."""
    path = folder / ENV_FILE
    text = env_text(socket)
    with contextlib.suppress(OSError):
        if not path.is_symlink() and path.read_text() == text:
            return
    # The name differs from the temporary names of ``metadata.write_set``:
    # its clean-up removes those.
    tmp = folder / f".env-{secrets.token_hex(8)}"
    try:
        tmp.write_text(text)
        os.chmod(tmp, 0o644)  # noqa: PTH101 - the umask can be narrower
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def write_old_env(folder: Path) -> None:
    """Write ``env`` of the layout before TASK-256 into ``folder`` (the host
    source of ``/opt/hagent``), for a machine of an image before version 11
    that keeps that layout. The socket is ``/run/hagent/hagent.sock`` there.
    Remove this with the old layout (TASK-256 follow-up)."""
    folder.mkdir(mode=0o755, parents=True, exist_ok=True)
    os.chmod(folder, 0o755)  # noqa: PTH101, S103 - each machine reads it
    write_env(folder, socket=OLD_SOCKET)


def write_bin_dir(folder: Path, programs: Mapping[str, bytes] | None = None) -> None:
    """Write the tools of the app into ``folder`` (the host source of
    ``/hagent/bin``) as one set. Each item of ``programs`` (file name to
    content) is executable, for example hagent-cli. The directory itself
    stays: each mount keeps its inode."""
    folder.mkdir(mode=0o755, parents=True, exist_ok=True)
    os.chmod(folder, 0o755)  # noqa: PTH101, S103 - each machine reads it
    found = dict(programs or {})
    if "README.md" in found:
        msg = "README.md is no program"
        raise ValueError(msg)
    files: dict[str, str | bytes] = {
        "README.md": _BIN_README.format(version=__version__)
        + (_CLI_README if CLI in found else _NO_CLI_README),
        **found,
    }
    write_set(folder, files, dirs=(), executable=found)


def write_tools(folder: Path, cli: Path = CLI_FILE) -> None:
    """Write hagent-cli and the README into ``folder``. An app with no build
    of hagent-cli writes only the README: its machines use the channel."""
    try:
        programs = {CLI: cli.read_bytes()}
    except OSError as err:
        _LOG.warning("no hagent-cli for the machines: %s", err)
        programs = {}
    write_bin_dir(folder, programs)
