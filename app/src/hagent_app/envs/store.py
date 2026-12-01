"""The approved environment files and the build state of each code agent.

The table ``code_envs`` (migration 1400) holds one row for each code agent.
The first call of ``ensure`` copies the base template into the row. Later
calls return the stored files and never read the template again.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from hagent_app.envs.files import EnvFiles, template

if TYPE_CHECKING:
    from collections.abc import Callable

    from hagent_app.storage import Database

BUILT = "env_built"
BUILD_FAILED = "env_build_failed"
# The app wrote the hash of its client wheel into the approved lock and the
# new environment is in force (TASK-93). The event has change lines, so the
# next turn prompt and the chat show it as an update entry.
CLIENT_UPDATED = "client_updated"
# The longest error text that a row or an event keeps.
ERROR_CHARS = 4000


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True, slots=True)
class EnvRecord:
    """One row of ``code_envs``."""

    files: EnvFiles
    digest: str
    built_digest: str | None
    build: str | None
    failed_digest: str | None
    error: str | None


class EnvStore:
    """Reads and writes ``code_envs``."""

    def __init__(self, db: Database, source: Callable[[], EnvFiles] = template) -> None:
        self._db = db
        self._source = source

    async def ensure(self, agent_id: str) -> EnvFiles:
        """The approved files of ``agent_id``. The first call stores a copy
        of the base template."""
        first = self._source()

        def run(conn: Any) -> EnvFiles:
            conn.execute(
                "INSERT INTO code_envs (agent_id, pyproject, lock, digest, "
                "approved_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (agent_id) DO NOTHING",
                (agent_id, first.pyproject, first.lock, first.digest, _now()),
            )
            row = conn.execute(
                "SELECT pyproject, lock FROM code_envs WHERE agent_id = ?",
                (agent_id,),
            ).fetchone()
            return EnvFiles(bytes(row[0]), bytes(row[1]))

        return await self._db.run(run)

    async def get(self, agent_id: str) -> EnvRecord | None:
        """The row of ``agent_id``, or ``None``."""

        def run(conn: Any) -> EnvRecord | None:
            row = conn.execute(
                "SELECT pyproject, lock, digest, built_digest, build, "
                "failed_digest, error FROM code_envs WHERE agent_id = ?",
                (agent_id,),
            ).fetchone()
            if row is None:
                return None
            return EnvRecord(
                EnvFiles(bytes(row[0]), bytes(row[1])),
                row[2],
                row[3],
                row[4],
                row[5],
                row[6],
            )

        return await self._db.run(run)

    async def built(self, agent_id: str, digest: str, build: str) -> None:
        """Record that the environment ``build`` from ``digest`` is in force."""
        now = _now()

        def run(conn: Any) -> None:
            conn.execute(
                "UPDATE code_envs SET built_digest = ?, build = ?, built_at = ?, "
                "failed_digest = NULL, failed_at = NULL, error = NULL "
                "WHERE agent_id = ?",
                (digest, build, now, agent_id),
            )
            _event(conn, agent_id, BUILT, {"digest": digest, "build": build}, now)

        await self._db.run(run)

    async def approve(
        self,
        agent_id: str,
        files: EnvFiles,
        build: str,
        *,
        also: tuple[str, dict[str, Any]] | None = None,
    ) -> None:
        """Store ``files`` as the approved files of ``agent_id``, with the
        build of them that is in force (TASK-66.9.2). The app calls it only
        after the build and its import check passed. ``also`` is one more
        event (kind and detail) in the same transaction."""
        now = _now()
        digest = files.digest

        def run(conn: Any) -> None:
            conn.execute(
                "UPDATE code_envs SET pyproject = ?, lock = ?, digest = ?, "
                "approved_at = ?, built_digest = ?, build = ?, built_at = ?, "
                "failed_digest = NULL, failed_at = NULL, error = NULL "
                "WHERE agent_id = ?",
                (
                    files.pyproject,
                    files.lock,
                    digest,
                    now,
                    digest,
                    build,
                    now,
                    agent_id,
                ),
            )
            _event(conn, agent_id, BUILT, {"digest": digest, "build": build}, now)
            if also is not None:
                _event(conn, agent_id, also[0], also[1], now)

        await self._db.run(run)

    async def failed(self, agent_id: str, digest: str, stage: str, error: str) -> None:
        """Record a failed build. The environment in force does not change."""
        now = _now()
        text = error[-ERROR_CHARS:]

        def run(conn: Any) -> None:
            conn.execute(
                "UPDATE code_envs SET failed_digest = ?, failed_at = ?, error = ? "
                "WHERE agent_id = ?",
                (digest, now, text, agent_id),
            )
            detail = {"digest": digest, "stage": stage, "error": text}
            _event(conn, agent_id, BUILD_FAILED, detail, now)

        await self._db.run(run)


def _event(
    conn: Any, agent_id: str, kind: str, detail: dict[str, Any], now: str
) -> None:
    conn.execute(
        "INSERT INTO code_repo_events (agent_id, kind, path, detail, created_at) "
        "VALUES (?, ?, NULL, ?, ?)",
        (agent_id, kind, json.dumps(detail), now),
    )
