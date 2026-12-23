"""The templates of machine agents: rows, the staged tar files and the step
that puts a template into a new machine (TASK-210.30, design-machine section
19).

- ``POST api/machine/template/check`` gives a ``Preview``.
- ``POST api/machine/agents`` builds the tar file of the pinned commit first,
  then creates the agent and its template row in one transaction. The tar
  file waits in ``<data>/machine-templates/<agent>.tar``.
- Before the first start of the machine, ``apply`` writes the files of
  ``template_files.py`` into the stopped machine. Then the tar file goes.

The deploy key of a private template is a secret. It goes into its own table.
The API never returns it, the backup export empties the table, and the row
goes with the agent. The app needs it again only when the tar file is lost
before the first start: ``apply`` then builds it again from the pinned
commit.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hagent_app.machine.template import Preview, TemplateError, TemplateGit
from hagent_app.machine.template_files import FileWrite, writes
from hagent_app.storage.database import Database, transaction

if TYPE_CHECKING:
    from hagent_app.agents import Agent
    from hagent_app.agents.definition import AgentDefinition

_LOG = logging.getLogger(__name__)
STAGING_DIR = "machine-templates"
# The known hosts file of the SSH template hosts, in the data folder
# (review I4). It holds public host keys only.
KNOWN_HOSTS = "machine-templates-known_hosts"
# Two checks or builds at the same time: each one runs git and holds a disk.
MAX_RUNNING = 2


@dataclass(frozen=True, slots=True)
class TemplateRecord:
    """The template of one machine agent."""

    agent_id: str
    url: str
    ref: str
    ref_kind: str
    commit: str
    base: str
    setup: str | None
    entry: str | None
    ports: list[dict[str, Any]]
    files: int
    bytes: int
    state: str
    error: str | None
    created_at: str
    applied_at: str | None
    has_key: bool = False

    def to_data(self) -> dict[str, Any]:
        """The JSON form. It never holds the key, only ``deploy_key``."""
        return {
            "url": self.url,
            "ref": self.ref,
            "ref_kind": self.ref_kind,
            "commit": self.commit,
            "base": self.base,
            "setup": self.setup,
            "agent": self.entry,
            "ports": self.ports,
            "files": self.files,
            "bytes": self.bytes,
            "state": self.state,
            "error": self.error,
            "created_at": self.created_at,
            "applied_at": self.applied_at,
            "deploy_key": self.has_key,
        }


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def insert(
    conn: sqlite3.Connection, agent_id: str, preview: Preview, key: str | None
) -> None:
    """Write the template row and the key row of a new agent. The caller
    holds the transaction of the create."""
    manifest = preview.manifest
    conn.execute(
        "INSERT INTO machine_templates (agent_id, url, ref, ref_kind, commit_id,"
        " base, setup, entry, ports, files, bytes, state, error, created_at,"
        " applied_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'staged', NULL, ?,"
        " NULL)",
        (
            agent_id,
            preview.url,
            preview.ref,
            preview.ref_kind,
            preview.commit,
            manifest.base,
            manifest.setup,
            manifest.agent,
            json.dumps([p.to_data() for p in manifest.ports]),
            preview.files,
            preview.bytes,
            _now(),
        ),
    )
    if key is not None:
        conn.execute(
            "INSERT INTO machine_template_keys (agent_id, key) VALUES (?, ?)",
            (agent_id, key),
        )


def insert_copy(conn: sqlite3.Connection, agent_id: str, source_id: str) -> None:
    """Give the new agent ``agent_id`` the template of ``source_id``, at the same
    commit (TASK-261.2). The caller holds the transaction. The app builds the
    tar file before the first start (``Templates.apply``)."""
    conn.execute(
        "INSERT INTO machine_templates (agent_id, url, ref, ref_kind, commit_id,"
        " base, setup, entry, ports, files, bytes, state, error, created_at,"
        " applied_at) SELECT ?, url, ref, ref_kind, commit_id, base, setup, entry,"
        " ports, files, bytes, 'staged', NULL, ?, NULL FROM machine_templates"
        " WHERE agent_id = ?",
        (agent_id, _now(), source_id),
    )


def get(conn: sqlite3.Connection, agent_id: str) -> TemplateRecord | None:
    row = conn.execute(
        "SELECT t.*, k.agent_id IS NOT NULL AS has_key FROM machine_templates t"
        " LEFT JOIN machine_template_keys k ON k.agent_id = t.agent_id"
        " WHERE t.agent_id = ?",
        (agent_id,),
    ).fetchone()
    if row is None:
        return None
    return TemplateRecord(
        agent_id=row["agent_id"],
        url=row["url"],
        ref=row["ref"],
        ref_kind=row["ref_kind"],
        commit=row["commit_id"],
        base=row["base"],
        setup=row["setup"],
        entry=row["entry"],
        ports=json.loads(row["ports"]),
        files=row["files"],
        bytes=row["bytes"],
        state=row["state"],
        error=row["error"],
        created_at=row["created_at"],
        applied_at=row["applied_at"],
        has_key=bool(row["has_key"]),
    )


def deploy_key(conn: sqlite3.Connection, agent_id: str) -> str | None:
    row = conn.execute(
        "SELECT key FROM machine_template_keys WHERE agent_id = ?", (agent_id,)
    ).fetchone()
    return None if row is None else str(row["key"])


def mark(
    conn: sqlite3.Connection, agent_id: str, state: str, error: str | None
) -> None:
    applied = _now() if state == "applied" else None
    with transaction(conn):
        conn.execute(
            "UPDATE machine_templates SET state = ?, error = ?,"
            " applied_at = COALESCE(?, applied_at) WHERE agent_id = ?",
            (state, error, applied, agent_id),
        )
        if state == "applied":
            # The machine has its files: the app needs the deploy key no
            # more (review I3).
            conn.execute(
                "DELETE FROM machine_template_keys WHERE agent_id = ?", (agent_id,)
            )


def delete(conn: sqlite3.Connection, agent_id: str) -> None:
    with transaction(conn):
        conn.execute("DELETE FROM machine_templates WHERE agent_id = ?", (agent_id,))
        conn.execute(
            "DELETE FROM machine_template_keys WHERE agent_id = ?", (agent_id,)
        )


type CreateAgent = Callable[
    [AgentDefinition, Callable[[sqlite3.Connection, str], None]], Awaitable[Agent]
]
type WriteFile = Callable[[FileWrite], Awaitable[None]]


class Templates:
    """The templates of the install. ``staging`` is the folder of the tar
    files; the app makes it with mode 0700."""

    def __init__(self, db: Database, staging: Path, git: TemplateGit) -> None:
        self._db = db
        self._staging = staging
        self.git = git
        self._running = asyncio.Semaphore(MAX_RUNNING)
        # The rebuild of a lost tar file runs under the lock of its agent,
        # so it has slots of its own: it never waits behind the checks of
        # the page (review I6). The time limit of each build bounds a wait.
        self._rebuilding = asyncio.Semaphore(MAX_RUNNING)

    def _folder(self) -> Path:
        self._staging.mkdir(mode=0o700, parents=True, exist_ok=True)
        return self._staging

    def tar_path(self, agent_id: str) -> Path:
        return self._staging / f"{agent_id}.tar"

    async def check(self, url: Any, ref: Any, key: Any) -> Preview:
        async with self._running:
            return await self.git.preview(url, ref, key)

    async def create(
        self,
        definition: AgentDefinition,
        template: dict[str, Any],
        key: Any,
        create_agent: CreateAgent,
    ) -> Agent:
        """Build the tar file of the pinned commit, then create the agent and
        the template row in one transaction."""
        folder = await asyncio.to_thread(self._folder)
        temporary = folder / f".build-{secrets.token_hex(8)}.tar"
        try:
            async with self._running:
                preview = await self.git.build(
                    template.get("url"),
                    template.get("ref"),
                    template.get("commit"),
                    key,
                    temporary,
                    ref_kind=template.get("ref_kind"),
                )
            secret = self.git.checked_key(template.get("url"), key)

            def also(conn: sqlite3.Connection, agent_id: str) -> None:
                insert(conn, agent_id, preview, secret)
                # Before the commit: the first start of the machine finds the
                # file at once.
                temporary.replace(self.tar_path(agent_id))

            agent = await create_agent(definition, also)
        finally:
            with contextlib.suppress(FileNotFoundError):
                await asyncio.to_thread(temporary.unlink)
        _LOG.info(
            "machine agent %s starts from template commit %s",
            agent.id,
            preview.commit[:12],
        )
        return agent

    async def record(self, agent_id: str) -> TemplateRecord | None:
        return await self._db.run(lambda c: get(c, agent_id))

    async def apply(self, agent_id: str, write: WriteFile) -> bool:
        """Write the template into the stopped machine of ``agent_id``, once.
        Return true when it wrote the files. The caller holds the lock of the
        agent and starts the machine after this step."""
        found = await self.record(agent_id)
        if found is None or found.state == "applied":
            return False
        tar = self.tar_path(agent_id)
        try:
            if not await asyncio.to_thread(tar.exists):
                await self._rebuild(found, tar)
            for item in writes(
                tar, setup=found.setup, entry=found.entry, commit=found.commit
            ):
                await write(item)
        except Exception as err:
            message = err.message if isinstance(err, TemplateError) else str(err)
            await self._db.run(lambda c: mark(c, agent_id, "staged", message[:600]))
            raise
        await self._db.run(lambda c: mark(c, agent_id, "applied", None))
        with contextlib.suppress(FileNotFoundError):
            await asyncio.to_thread(tar.unlink)
        _LOG.info("machine of agent %s got its template files", agent_id)
        return True

    async def _rebuild(self, found: TemplateRecord, tar: Path) -> None:
        """Build the lost tar file again from the pinned commit."""
        key = await self._db.run(lambda c: deploy_key(c, found.agent_id))
        await asyncio.to_thread(self._folder)
        async with self._rebuilding:
            await self.git.build(
                found.url, found.ref, found.commit, key, tar, ref_kind=found.ref_kind
            )

    async def forget(self, agent_id: str) -> None:
        """Remove the rows, the key and the tar file of a deleted agent."""
        await self._db.run(lambda c: delete(c, agent_id))
        with contextlib.suppress(FileNotFoundError):
            await asyncio.to_thread(self.tar_path(agent_id).unlink)

    async def sweep(self, live: set[str]) -> None:
        """Remove the tar files of agents that do not exist, and the builds of
        a create that an app stop cut."""

        def run() -> None:
            if not self._staging.is_dir():
                return
            for entry in self._staging.iterdir():
                stem = entry.name.removesuffix(".tar")
                if entry.name.startswith(".build-") or stem not in live:
                    with contextlib.suppress(OSError):
                        os.unlink(entry)  # noqa: PTH108 - one file

        await asyncio.to_thread(run)
