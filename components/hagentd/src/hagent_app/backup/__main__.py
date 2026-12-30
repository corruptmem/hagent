"""The export and the restore of the agent state (TASK-209.3,
``hagent_app.backup.export``).

- ``python -m hagent_app.backup export [--output FILE] [--machines]``: write an
  export file. The default is ``<data>/exports/hagent-export-<time>.tar.gz``. The
  app can run. With ``--machines``, the export also holds the root file system of
  each machine, and the app must run.
- ``python -m hagent_app.backup restore FILE [--data-dir DIR]
  [--new-identity]``: write an export file into an empty data folder. The
  app must not run on that folder. The app makes the machines of the export
  before the first start of their agents.

The exit status of ``export``: 0 done, 1 no export, 2 a wrong argument or
configuration, 3 an export without one or more of the machines. ``restore`` has
the same: 3 says that the export has no archive for one or more machines.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

from hagent_app.backup.export import ExportError, default_output, export, restore
from hagent_app.backup.machines import Index
from hagent_app.config import DEFAULT_DATA_DIR, ConfigError, load_config

_LOG = logging.getLogger("hagent_app.backup")


# The export is valid, but a machine is not in it.
MISSING_MACHINES = 3


def _shown(text: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in text)


def _machines(index: Index | None) -> int:
    """Name each machine agent, and say if its machine is in the export. Return the
    exit status."""
    if index is None:
        _LOG.info("the export holds no machines; --machines adds them")
        return 0
    for held in index.machines:
        _LOG.info(
            "in the export: the machine of %s (%s)", _shown(held.name), held.agent
        )
    for new in index.none:
        _LOG.info("no machine yet: %s (%s)", _shown(new.name), new.agent)
    for failed in index.failed:
        _LOG.error(
            "NOT in the export: the machine of %s (%s): %s",
            _shown(failed.name),
            failed.agent,
            _shown(failed.error),
        )
    return MISSING_MACHINES if index.failed else 0


async def export_command(output: Path | None, machines: bool = False) -> int:
    """Write an export file. Return the exit status."""
    config = load_config(_env())
    target = output or default_output(config.data_dir)
    try:
        result = await export(config, target, machines=machines)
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
    return _machines(result.machines)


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
    return _machines(result.machines)


def _env() -> dict[str, str]:
    # The commands do not connect to HA. ``load_config`` needs the URL and
    # the token only for the HA connection of the app.
    env = dict(os.environ)
    env.setdefault("HAGENT_HA_URL", "ws://unused")
    env.setdefault("HAGENT_HA_TOKEN", "unused")
    return env


def main(argv: list[str]) -> int:
    """Run ``export`` or ``restore``. Return the exit status."""
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    parser = argparse.ArgumentParser(prog="python -m hagent_app.backup")
    sub = parser.add_subparsers(dest="command", required=True)
    out = sub.add_parser("export", help="write an export file of the agent state")
    out.add_argument("--output", type=Path, help="the export file to write")
    out.add_argument(
        "--machines",
        action="store_true",
        help="add the root file system of each machine",
    )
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
            return asyncio.run(export_command(args.output, args.machines))
        except ConfigError as err:
            _LOG.error("configuration error: %s", err)
            return 2
    return restore_command(args.archive, args.data_dir, args.new_identity)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
