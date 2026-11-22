"""File modes of the app data folder (review-36 M2).

The sandbox runs as other users in the same container. bwrap reaches the
workspace folders by path, so the data folder must let other users pass
through it (the search bit). It must not let them list it or read the
files in it. So:

- the app process uses the file mode creation mask 077: each new file is
  for the app user only;
- at start, the data folder gets mode 0711 (search only for others);
- at start, each existing file at the top of the data folder loses its
  group and other bits (the database, the scheduler store, the link
  secret).
"""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

_LOG = logging.getLogger(__name__)

UMASK = 0o077
DATA_FOLDER_MODE = 0o711


def set_umask() -> None:
    """Make each new file and folder of the app private to the app user."""
    os.umask(UMASK)


def secure_data_folder(folder: Path) -> list[str]:
    """Set the modes of the data folder and of the files at its top.

    It changes only entries that the app user owns, and follows no symlink.
    It returns the names of the files whose mode changed.
    """
    changed: list[str] = []
    uid = os.geteuid()
    info = os.lstat(folder)
    if (
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == uid
        and stat.S_IMODE(info.st_mode) != DATA_FOLDER_MODE
    ):
        folder.chmod(DATA_FOLDER_MODE)
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for name in os.listdir(fd):  # noqa: PTH208 - a descriptor, not a path
            entry = os.stat(name, dir_fd=fd, follow_symlinks=False)
            mode = stat.S_IMODE(entry.st_mode)
            if stat.S_ISREG(entry.st_mode) and entry.st_uid == uid and mode & 0o077:
                os.chmod(name, mode & 0o700, dir_fd=fd)
                changed.append(name)
    finally:
        os.close(fd)
    if changed:
        _LOG.info("made %d data files private to the app user", len(changed))
    return changed
