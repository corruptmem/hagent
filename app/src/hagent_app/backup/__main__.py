"""The backup commands of the Supervisor (TASK-135).

``config.yaml`` names them in ``backup_pre`` and ``backup_post``. The
Supervisor runs them in the app container, around its copy of ``/data``:

- ``python -m hagent_app.backup pre``: pause the git writes of the running
  app, write the marker, then make a snapshot of each database. Exit 0 on
  success, also when the app does not run (its files are closed). Exit 1
  on a failure: the command removes the marker and the snapshots, the
  Supervisor fails the backup of the app, and the app resumes.
- ``python -m hagent_app.backup post``: remove the snapshots and the
  marker, log the time of the backup, and resume the git writes.

The s6 ``finish`` script runs one more command after an app exit with an
error (also a kill by a signal):

- ``python -m hagent_app.backup stopped``: when the marker of a backup
  exists, make each snapshot again from the closed database
  (``refresh_snapshots``). It ends in ``STOPPED_SECONDS``.

The export and the restore of the agent state (TASK-209.3,
``hagent_app.backup.export``):

- ``python -m hagent_app.backup export [--output FILE]``: write an export
  file. The default is ``<data>/exports/hagent-export-<time>.tar.gz``. The
  app can run.
- ``python -m hagent_app.backup restore FILE [--data-dir DIR]
  [--new-identity]``: write an export file into an empty data folder. The
  app must not run on that folder.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import sys
import time
from pathlib import Path

from hagent_app.backup.control import send, socket_path
from hagent_app.backup.export import ExportError, default_output, export, restore
from hagent_app.backup.snapshot import (
    SnapshotError,
    begin_backup,
    database_files,
    end_backup,
    make_snapshot,
    refresh_snapshots,
)
from hagent_app.config import DEFAULT_DATA_DIR, ConfigError, load_config

_LOG = logging.getLogger("hagent_app.backup")

# The most seconds of the ``stopped`` command. The s6 ``finish`` script
# has 15 s (``timeout-finish``) and must still stop the container after it.
STOPPED_SECONDS = 10.0
# The start of this process: the renewal budget counts from here, so the
# imports of a slow machine are inside it (TASK-135 re-review R2).
# Only when this module runs as ``python -m hagent_app.backup``; an import
# (tests) counts from the call.
_PROCESS_START = time.monotonic() if __name__ == "__main__" else None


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
    databases = database_files(config)
    try:
        # The marker goes first: a crash after a snapshot and before the
        # marker would leave a snapshot that the next start cannot judge.
        await asyncio.to_thread(begin_backup, config.data_dir, databases)
        for database in databases:
            made = await asyncio.to_thread(make_snapshot, database)
            if made is not None:
                _LOG.info("made the snapshot %s", made.name)
    except (SnapshotError, OSError) as err:
        _LOG.error("%s", err)
        with contextlib.suppress(OSError):
            await asyncio.to_thread(end_backup, config.data_dir, databases)
        if answer is not None:
            await send(path, "resume")
        return 1
    return 0


async def post() -> int:
    """Remove the snapshots, then resume the app."""
    config = load_config(_env())
    marker = await asyncio.to_thread(
        end_backup, config.data_dir, database_files(config)
    )
    if marker is None:
        _LOG.info("no backup marker; removed the snapshots")
    else:
        _LOG.info("the backup took %.0f s; removed the snapshots", marker.age())
    answer = await send(socket_path(), "resume")
    if answer is not None and not answer.get("ok"):
        _LOG.error("the app cannot resume: %s", answer.get("error"))
        return 1
    return 0


async def stopped() -> int:
    """Renew the snapshots after an app exit with an error."""
    config = load_config(_env())
    start = _PROCESS_START if _PROCESS_START is not None else time.monotonic()
    deadline = start + STOPPED_SECONDS
    made = await asyncio.to_thread(
        refresh_snapshots, config.data_dir, database_files(config), deadline
    )
    if made:
        _LOG.info("renewed %d backup snapshots after the app stopped", made)
    return 0


async def export_command(output: Path | None) -> int:
    """Write an export file. Return the exit status."""
    config = load_config(_env())
    target = output or default_output(config.data_dir)
    try:
        result = await export(config, target)
    except ExportError as err:
        _LOG.error("%s", err)
        return 1
    _LOG.info(
        "wrote %s: %d agents, %d files, %d bytes",
        result.path,
        result.agents,
        result.files,
        result.size,
    )
    return 0


def restore_command(archive: Path, data_dir: Path | None, new_identity: bool) -> int:
    """Write an export file into an empty data folder."""
    target = data_dir or Path(os.environ.get("HAGENT_DATA_DIR", DEFAULT_DATA_DIR))
    try:
        result = restore(archive, target, new_identity=new_identity)
    except ExportError as err:
        _LOG.error("%s", err)
        return 1
    manifest = result.manifest
    _LOG.info(
        "restored the export of %s into %s: %d agents, %d files%s",
        manifest.get("created_at"),
        target,
        len(manifest.get("agents", [])),
        result.files,
        "; new installation ID and link secret at the first start"
        if new_identity
        else "",
    )
    for name in result.skipped:
        _LOG.warning("left out %s", name)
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
    commands = {"pre": pre, "post": post, "stopped": stopped}
    if argv[:1] in (["export"], ["restore"]):
        return _transfer(argv)
    if len(argv) != 1 or argv[0] not in commands:
        _LOG.error("usage: python -m hagent_app.backup pre|post|stopped|export|restore")
        return 2
    try:
        return asyncio.run(commands[argv[0]]())
    except ConfigError as err:
        _LOG.error("configuration error: %s", err)
        return 2


def _transfer(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m hagent_app.backup")
    sub = parser.add_subparsers(dest="command", required=True)
    out = sub.add_parser("export", help="write an export file of the agent state")
    out.add_argument("--output", type=Path, help="the export file to write")
    back = sub.add_parser("restore", help="restore an export into an empty folder")
    back.add_argument("archive", type=Path, help="the export file")
    back.add_argument("--data-dir", type=Path, help="the empty data folder")
    back.add_argument(
        "--new-identity",
        action="store_true",
        help="drop the installation ID and the link secret",
    )
    args = parser.parse_args(argv)
    if args.command == "export":
        try:
            return asyncio.run(export_command(args.output))
        except ConfigError as err:
            _LOG.error("configuration error: %s", err)
            return 2
    return restore_command(args.archive, args.data_dir, args.new_identity)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
