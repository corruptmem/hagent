"""Migration sources for the tests of a migration."""

from __future__ import annotations

from pathlib import Path

from hagent_app.storage.migrate import default_source

# TASK-159 drops the approval and change request tables. The tests of older
# migrations that write these tables migrate to the version before it.
REMOVE_APPROVALS = 20261205123517
# TASK-255.3 drops the tables of the pipeline harness. The tests of older
# migrations that read these tables migrate to the version before it.
DROP_PIPELINE = 20261218224337
# TASK-255.4 drops the tables of the code harness. The tests of older
# migrations that read these tables migrate to the version before it.
DROP_CODE_HARNESS = 20261222231504
# TASK-255.5 drops the tables of the knowledge stores. The tests of older
# migrations that read these tables migrate to the version before it.
DROP_KNOWLEDGE = 20261223002654


def before(folder: Path, version: int) -> Path:
    """A folder with each migration file below ``version``."""
    early = folder / f"migrations_before_{version}"
    early.mkdir(parents=True, exist_ok=True)
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name.split("_")[0]) < version:
            (early / item.name).write_text(item.read_text())
    return early
