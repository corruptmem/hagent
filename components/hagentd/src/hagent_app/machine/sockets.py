"""The host sockets of a machine (design-machine section 3.1)."""

from __future__ import annotations

import logging
import os
from pathlib import Path

_LOG = logging.getLogger(__name__)


def give_socket(path: Path, owner: int | None) -> None:
    """Give a new socket its mode and its owner. ``owner`` is the host user ID
    that maps to root in the machine, or ``None``.

    Mode 0600: only root in the machine and host root connect. The directory
    refuses the other host users too (TASK-259, ``Machines._channel_dir``)."""
    os.chmod(path, 0o600)  # noqa: PTH101 - section 3.1
    if owner is None:
        return
    try:
        os.chown(path, owner, owner)
    except OSError as err:
        _LOG.warning("cannot give the socket %s to %d: %s", path, owner, err)
