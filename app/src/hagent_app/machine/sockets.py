"""The host sockets of a machine (design-machine section 3.1)."""

from __future__ import annotations

import logging
import os
from pathlib import Path

_LOG = logging.getLogger(__name__)


def give_socket(path: Path, owner: int | None) -> None:
    """Give a new socket its mode and its owner. ``owner`` is the host user ID
    that maps to root in the machine, or ``None``.

    Mode 0666: root in the machine connects also when the owner does not map.
    The directory (0700, owned by root in the machine) keeps each other host
    user except root away from the socket."""
    os.chmod(path, 0o666)  # noqa: PTH101, S103 - section 3.1
    if owner is None:
        return
    try:
        os.chown(path, owner, owner)
    except OSError as err:
        _LOG.warning("cannot give the socket %s to %d: %s", path, owner, err)
