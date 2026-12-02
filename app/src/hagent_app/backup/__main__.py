"""The backup commands of the Supervisor (TASK-135).

``config.yaml`` names them in ``backup_pre`` and ``backup_post``. The
Supervisor runs them in the app container, around its copy of ``/data``:

- ``python -m hagent_app.backup pre``: pause the git writes of the running
  app, then make a snapshot of each database. Exit 0 on success, also when
  the app does not run (its files are closed). Exit 1 on a failure: the
  Supervisor then fails the backup of the app, and the app resumes.
- ``python -m hagent_app.backup post``: remove the snapshots and resume the
  git writes.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys

from hagent_app.backup.control import send, socket_path
from hagent_app.backup.snapshot import (
    SnapshotError,
    database_files,
    make_snapshot,
    remove_snapshots,
)
from hagent_app.config import ConfigError, load_config

_LOG = logging.getLogger("hagent_app.backup")


async def pre() -> int:
    """Pause the app, then make the snapshots."""
    config = load_config(_env())
    path = socket_path()
    answer = await send(path, "pause")
    if answer is None:
        _LOG.info("the app does not run; no pause")
    elif not answer.get("ok"):
        _LOG.error("the app cannot pause: %s", answer.get("error"))
        return 1
    try:
        for database in database_files(config):
            made = await asyncio.to_thread(make_snapshot, database)
            if made is not None:
                _LOG.info("made the snapshot %s", made.name)
    except (SnapshotError, OSError) as err:
        _LOG.error("%s", err)
        if answer is not None:
            await send(path, "resume")
        return 1
    return 0


async def post() -> int:
    """Remove the snapshots, then resume the app."""
    config = load_config(_env())
    removed = await asyncio.to_thread(remove_snapshots, database_files(config))
    _LOG.info("removed %d snapshots", removed)
    answer = await send(socket_path(), "resume")
    if answer is not None and not answer.get("ok"):
        _LOG.error("the app cannot resume: %s", answer.get("error"))
        return 1
    return 0


def _env() -> dict[str, str]:
    # The commands do not connect to HA. ``load_config`` needs a token only
    # for the HA connection of the app.
    env = dict(os.environ)
    env.setdefault("HAGENT_HA_TOKEN", env.get("SUPERVISOR_TOKEN") or "unused")
    return env


def main(argv: list[str]) -> int:
    """Run ``pre`` or ``post``. Return the exit status."""
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    commands = {"pre": pre, "post": post}
    if len(argv) != 1 or argv[0] not in commands:
        _LOG.error("usage: python -m hagent_app.backup pre|post")
        return 2
    try:
        return asyncio.run(commands[argv[0]]())
    except ConfigError as err:
        _LOG.error("configuration error: %s", err)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
