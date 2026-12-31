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

import logging
import os
import secrets
import stat
from collections.abc import Mapping
from pathlib import Path

from hagent_app import __version__
from hagent_app.machine.metadata import write_set

# Section 3.3. The key and token values are dummy values: the channel
# ignores them, and the identity comes from the socket.
CHANNEL_URL = "http://127.0.0.1:3180"
ENV: tuple[tuple[str, str], ...] = (
    ("HAGENT_URL", CHANNEL_URL),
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
ENV_MODE = 0o644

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


def env_text() -> str:
    """The text of ``/hagent/run/env``."""
    return "".join(f"{name}={value}\n" for name, value in ENV)


def _is_current(path: Path, text: bytes) -> bool:
    """True when ``path`` is a plain file of the app that each user can read, with
    exactly ``text``. It follows no link and reads no more than it must."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(fd)
        return (
            stat.S_ISREG(info.st_mode)
            and stat.S_IMODE(info.st_mode) == ENV_MODE
            and info.st_uid == os.geteuid()
            and file.read(len(text) + 1) == text
        )


def write_env(folder: Path) -> None:
    """Write ``env`` into ``folder`` (the host source of ``/hagent/run``)
    with an atomic rename. No write when the file is current: a file with another
    owner, type or mode is not."""
    path = folder / ENV_FILE
    text = env_text().encode()
    if _is_current(path, text):
        return
    # The name differs from the temporary names of ``metadata.write_set``:
    # its clean-up removes those.
    tmp = folder / f".env-{secrets.token_hex(8)}"
    try:
        tmp.write_bytes(text)
        os.chmod(tmp, ENV_MODE)  # noqa: PTH101 - the umask can be narrower
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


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
