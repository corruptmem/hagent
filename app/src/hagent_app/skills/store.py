"""The SQL of the skill library (migration ``1310_skills.sql``).

Each function takes a connection and runs on the database thread. The
service (``skills/service.py``) holds the rules: visibility, who can write
what, and the import flow.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from hagent_app.skills.format import SkillDoc, extra_json
from hagent_app.storage import transaction
from hagent_app.tools.stores import StoreError

SOURCES = ("operator", "url", "git", "agent")


class SkillError(StoreError):
    """A skill call failed. ``status`` is the HTTP status for the API."""

    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(code, message)
        self.status = status


class SkillInUseError(SkillError):
    """A removal of a shared skill that an agent or a default names."""

    def __init__(self, name: str, users: SkillUsers) -> None:
        super().__init__(
            "skill_in_use", f"the skill {name!r} is in use: turn it off first", 409
        )
        self.users = users


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True, slots=True)
class SkillSource:
    """Where a skill came from (``skills.source*`` columns)."""

    kind: str = "operator"
    url: str | None = None
    ref: str | None = None
    path: str | None = None
    pin: str | None = None

    def to_data(self) -> dict[str, Any]:
        """The JSON form."""
        return {
            "kind": self.kind,
            "url": self.url,
            "ref": self.ref,
            "path": self.path,
            "pin": self.pin,
        }


@dataclass(frozen=True, slots=True)
class Skill:
    """One skill with the summary of its current version."""

    id: str
    name: str
    owner_agent_id: str | None
    source: SkillSource
    promoted_from: str | None
    current_version: int
    description: str
    size: int
    sha256: str
    created_at: str
    updated_at: str

    @property
    def shared(self) -> bool:
        """True for a skill of the shared library."""
        return self.owner_agent_id is None

    def to_data(self) -> dict[str, Any]:
        """The JSON form for the API."""
        return {
            "id": self.id,
            "name": self.name,
            "owner_agent_id": self.owner_agent_id,
            "shared": self.shared,
            "source": self.source.to_data(),
            "promoted_from": self.promoted_from,
            "version": self.current_version,
            "description": self.description,
            "size": self.size,
            "sha256": self.sha256,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True, slots=True)
class SkillVersion:
    """One version of a skill. A version never changes."""

    skill_id: str
    version: int
    description: str
    text: str
    sha256: str
    size: int
    author_agent_id: str | None
    source_pin: str | None
    note: str
    created_at: str
    files: dict[str, str] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    def summary(self) -> dict[str, Any]:
        """The JSON form without the text, for a version list."""
        return {
            "version": self.version,
            "description": self.description,
            "sha256": self.sha256,
            "size": self.size,
            "author_agent_id": self.author_agent_id,
            "source_pin": self.source_pin,
            "note": self.note,
            "created_at": self.created_at,
            "files": sorted(self.files),
        }

    def to_data(self) -> dict[str, Any]:
        """The full JSON form, with the text and the files."""
        data = self.summary()
        data.update(
            skill_id=self.skill_id,
            text=self.text,
            file_text=dict(self.files),
            extra=dict(self.extra),
        )
        return data


_SKILL_COLUMNS = (
    "s.id, s.name, s.owner_agent_id, s.source, s.source_url, s.source_ref, "
    "s.source_path, s.source_pin, s.promoted_from, s.current_version, "
    "s.created_at, s.updated_at, v.description, v.size, v.sha256"
)
_SKILL_FROM = (
    "FROM skills s JOIN skill_versions v "
    "ON v.skill_id = s.id AND v.version = s.current_version"
)


def _skill(row: sqlite3.Row) -> Skill:
    return Skill(
        id=row["id"],
        name=row["name"],
        owner_agent_id=row["owner_agent_id"],
        source=SkillSource(
            row["source"],
            row["source_url"],
            row["source_ref"],
            row["source_path"],
            row["source_pin"],
        ),
        promoted_from=row["promoted_from"],
        current_version=int(row["current_version"]),
        description=row["description"],
        size=int(row["size"]),
        sha256=row["sha256"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _version(row: sqlite3.Row) -> SkillVersion:
    return SkillVersion(
        skill_id=row["skill_id"],
        version=int(row["version"]),
        description=row["description"],
        text=row["text"],
        sha256=row["sha256"],
        size=int(row["size"]),
        author_agent_id=row["author_agent_id"],
        source_pin=row["source_pin"],
        note=row["note"],
        created_at=row["created_at"],
        files=json.loads(row["files"]),
        extra=json.loads(row["extra"]),
    )


def list_skills(
    conn: sqlite3.Connection,
    *,
    owners: Sequence[str | None] | None = None,
) -> list[Skill]:
    """The skills of the owners, sorted by name. ``None`` owner: shared.

    ``owners`` ``None`` lists every skill.
    """
    sql = f"SELECT {_SKILL_COLUMNS} {_SKILL_FROM}"
    params: list[Any] = []
    if owners is not None:
        agents = [o for o in owners if o is not None]
        parts = []
        if None in owners:
            parts.append("s.owner_agent_id IS NULL")
        if agents:
            parts.append(f"s.owner_agent_id IN ({','.join('?' * len(agents))})")
            params += agents
        if not parts:
            return []
        sql += " WHERE " + " OR ".join(parts)
    sql += " ORDER BY s.name, s.owner_agent_id IS NOT NULL, s.owner_agent_id"
    return [_skill(r) for r in conn.execute(sql, params)]


def get_skill(conn: sqlite3.Connection, skill_id: str) -> Skill | None:
    """One skill, or ``None``."""
    row = conn.execute(
        f"SELECT {_SKILL_COLUMNS} {_SKILL_FROM} WHERE s.id = ?",
        (skill_id,),
    ).fetchone()
    return _skill(row) if row is not None else None


def find_skill(
    conn: sqlite3.Connection, name: str, owner_agent_id: str | None
) -> Skill | None:
    """The skill with this name and owner, or ``None``."""
    params: tuple[str, ...]
    if owner_agent_id is None:
        where, params = "s.name = ? AND s.owner_agent_id IS NULL", (name,)
    else:
        where, params = "s.name = ? AND s.owner_agent_id = ?", (name, owner_agent_id)
    row = conn.execute(
        f"SELECT {_SKILL_COLUMNS} {_SKILL_FROM} WHERE {where}",
        params,
    ).fetchone()
    return _skill(row) if row is not None else None


def list_versions(conn: sqlite3.Connection, skill_id: str) -> list[SkillVersion]:
    """Every version of a skill, newest first."""
    rows = conn.execute(
        "SELECT * FROM skill_versions WHERE skill_id = ? ORDER BY version DESC",
        (skill_id,),
    )
    return [_version(r) for r in rows]


def get_version(
    conn: sqlite3.Connection, skill_id: str, version: int | None = None
) -> SkillVersion | None:
    """One version of a skill, or the current version. ``None`` if missing."""
    if version is None:
        row = conn.execute(
            "SELECT v.* FROM skill_versions v JOIN skills s ON s.id = v.skill_id "
            "AND s.current_version = v.version WHERE s.id = ?",
            (skill_id,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM skill_versions WHERE skill_id = ? AND version = ?",
            (skill_id, version),
        ).fetchone()
    return _version(row) if row is not None else None


def _insert_version(  # noqa: PLR0913, PLR0917
    conn: sqlite3.Connection,
    skill_id: str,
    version: int,
    doc: SkillDoc,
    author: str | None,
    pin: str | None,
    note: str,
    now: str,
) -> None:
    conn.execute(
        "INSERT INTO skill_versions (skill_id, version, description, text, files, "
        "extra, sha256, size, author_agent_id, source_pin, note, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            skill_id,
            version,
            doc.description,
            doc.text,
            json.dumps(
                dict(doc.files), sort_keys=True, ensure_ascii=False, allow_nan=False
            ),
            extra_json(doc),
            doc.sha256(),
            doc.size,
            author,
            pin,
            note[:500],
            now,
        ),
    )


def _name_taken(name: str, owner: str | None) -> SkillError:
    where = "the shared library" if owner is None else f"agent {owner}"
    return SkillError(
        "name_taken", f"{where} already has a skill named {name!r}", status=409
    )


def create_skill(  # noqa: PLR0913
    conn: sqlite3.Connection,
    doc: SkillDoc,
    *,
    owner_agent_id: str | None,
    source: SkillSource,
    author: str | None,
    note: str = "",
) -> Skill:
    """Create a skill with version 1. Raise ``SkillError`` on a name clash."""
    if source.kind not in SOURCES:
        msg = f"unknown skill source {source.kind!r}"
        raise ValueError(msg)
    skill_id = uuid.uuid4().hex
    now = _now()
    with transaction(conn):
        if find_skill(conn, doc.name, owner_agent_id) is not None:
            raise _name_taken(doc.name, owner_agent_id)
        conn.execute(
            "INSERT INTO skills (id, name, owner_agent_id, source, source_url, "
            "source_ref, source_path, source_pin, current_version, created_at, "
            "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
            (
                skill_id,
                doc.name,
                owner_agent_id,
                source.kind,
                source.url,
                source.ref,
                source.path,
                source.pin,
                now,
                now,
            ),
        )
        _insert_version(conn, skill_id, 1, doc, author, source.pin, note, now)
    skill = get_skill(conn, skill_id)
    assert skill is not None  # noqa: S101 - just written
    return skill


def add_version(  # noqa: PLR0913
    conn: sqlite3.Connection,
    skill_id: str,
    doc: SkillDoc,
    *,
    author: str | None,
    note: str = "",
    source: SkillSource | None = None,
    base_version: int | None = None,
) -> tuple[Skill, bool]:
    """Add a version. Return the skill and whether the content changed.

    The name cannot change. Content equal to the current version adds no
    version, but a new ``source`` (for example a new pin) is still saved.
    """
    now = _now()
    with transaction(conn):
        skill = get_skill(conn, skill_id)
        if skill is None:
            msg = f"no skill with ID {skill_id}"
            raise SkillError("not_found", msg, status=404)
        if base_version is not None and base_version != skill.current_version:
            msg = f"the skill is at version {skill.current_version}, not {base_version}"
            raise SkillError("version_conflict", msg, status=409)
        if doc.name != skill.name:
            msg = f"the skill is named {skill.name!r}; the text names {doc.name!r}"
            raise SkillError("name_mismatch", msg)
        changed = doc.sha256() != skill.sha256
        if changed:
            version = skill.current_version + 1
            pin = source.pin if source is not None else None
            _insert_version(conn, skill_id, version, doc, author, pin, note, now)
            conn.execute(
                "UPDATE skills SET current_version = ?, updated_at = ? WHERE id = ?",
                (version, now, skill_id),
            )
        if source is not None:
            conn.execute(
                "UPDATE skills SET source_url = ?, source_ref = ?, source_path = ?, "
                "source_pin = ?, updated_at = ? WHERE id = ?",
                (source.url, source.ref, source.path, source.pin, now, skill_id),
            )
    updated = get_skill(conn, skill_id)
    assert updated is not None  # noqa: S101 - just written
    return updated, changed


def promote_skill(conn: sqlite3.Connection, skill_id: str) -> Skill:
    """Move an agent skill to the shared library. Keep its versions."""
    with transaction(conn):
        skill = get_skill(conn, skill_id)
        if skill is None:
            msg = f"no skill with ID {skill_id}"
            raise SkillError("not_found", msg, status=404)
        if skill.shared:
            msg = "the skill is already in the shared library"
            raise SkillError("already_shared", msg, status=409)
        if find_skill(conn, skill.name, None) is not None:
            raise _name_taken(skill.name, None)
        conn.execute(
            "UPDATE skills SET owner_agent_id = NULL, promoted_from = ?, "
            "updated_at = ? WHERE id = ?",
            (skill.owner_agent_id, _now(), skill_id),
        )
    promoted = get_skill(conn, skill_id)
    assert promoted is not None  # noqa: S101 - just written
    return promoted


@dataclass(frozen=True, slots=True)
class SkillUsers:
    """Who names a shared skill: the live agents (ID and name), and the agent
    types with the skill on for new agents."""

    agents: tuple[tuple[str, str], ...] = ()
    kinds: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.agents or self.kinds)

    def to_data(self) -> dict[str, Any]:
        """The JSON form for the details of an error."""
        return {
            "agents": [{"id": i, "name": n} for i, n in self.agents],
            "new_agents_of": list(self.kinds),
        }


_DEFAULT_SETTING = ".library_skills_default"


def skill_users(conn: sqlite3.Connection, name: str) -> SkillUsers:
    """Who names the shared skill ``name``: the definition of a live agent
    (``skills`` and ``library_skills``), a model-call handler, and the
    setting ``library_skills_default`` of an agent type."""
    agents = conn.execute(
        "SELECT a.id, json_extract(v.definition, '$.name') AS name FROM agents a "
        "JOIN agent_versions v ON v.agent_id = a.id AND v.version = a.current_version "
        "WHERE a.deleted_at IS NULL AND ("
        "EXISTS (SELECT 1 FROM json_each(v.definition, '$.library_skills') j "
        "WHERE j.value = :name) "
        "OR EXISTS (SELECT 1 FROM json_each(v.definition, '$.skills') j "
        "WHERE json_extract(j.value, '$.name') = :name) "
        "OR EXISTS (SELECT 1 FROM rules r JOIN rule_versions rv "
        "ON rv.rule_id = r.id AND rv.version IN (r.current_version, r.latest_version), "
        "json_each(rv.spec, '$.action.skills') j "
        "WHERE r.agent_id = a.id AND r.deleted_at IS NULL "
        "AND json_extract(j.value, '$.name') = :name)) "
        "ORDER BY name, a.id",
        {"name": name},
    ).fetchall()
    defaults = conn.execute(
        "SELECT key, value FROM app_settings WHERE key LIKE '%' || ? ORDER BY key",
        (_DEFAULT_SETTING,),
    ).fetchall()
    kinds = []
    for row in defaults:
        names = json.loads(row["value"])
        if isinstance(names, list) and name in names:
            kinds.append(str(row["key"]).removesuffix(_DEFAULT_SETTING))
    return SkillUsers(
        tuple((r["id"], str(r["name"] or r["id"])) for r in agents), tuple(kinds)
    )


def delete_skill(conn: sqlite3.Connection, skill_id: str) -> None:
    """Delete a skill and its versions. A shared skill that an agent or a
    default names stays: raise ``SkillInUseError``."""
    with transaction(conn):
        skill = get_skill(conn, skill_id)
        if skill is not None and skill.shared:
            users = skill_users(conn, skill.name)
            if users:
                raise SkillInUseError(skill.name, users)
        cursor = conn.execute("DELETE FROM skills WHERE id = ?", (skill_id,))
        if cursor.rowcount == 0:
            msg = f"no skill with ID {skill_id}"
            raise SkillError("not_found", msg, status=404)
