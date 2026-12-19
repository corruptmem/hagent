"""The migration that gives the live code agents the default library skills
(TASK-115), and its revert file.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from hagent_app.agents import store
from hagent_app.skills_library import DEFAULT_LIBRARY_SKILLS, library_names
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import definition

MIGRATION = "20261202120832_library_skills.sql"
REVERT = (
    Path(__file__).resolve().parents[1]
    / "src/hagent_app/storage/revert/20261202120832_library_skills.sql"
)


def _selection(conn: object, agent_id: str) -> object:
    row = conn.execute(  # type: ignore[attr-defined]
        "SELECT json_extract(definition, '$.library_skills') FROM agent_versions "
        "WHERE agent_id = ? ORDER BY version DESC LIMIT 1",
        (agent_id,),
    ).fetchone()
    return None if row[0] is None else json.loads(row[0])


def test_the_migration_list_is_the_built_in_default_set() -> None:
    """The SQL list and DEFAULT_LIBRARY_SKILLS cannot drift, and each name
    is a skill of the library."""
    text = (default_source() / MIGRATION).read_text()
    names = re.findall(r"^\s+'([a-z0-9-]+)',?$", text, flags=re.MULTILINE)
    assert tuple(names) == DEFAULT_LIBRARY_SKILLS
    assert set(DEFAULT_LIBRARY_SKILLS) <= library_names()


def test_live_code_agents_get_the_default_set(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, default_source())
    code = store.create_agent(
        conn, store.parse_definition(json.dumps(definition(kind="code")))
    )
    chosen = store.create_agent(
        conn,
        store.parse_definition(
            json.dumps(
                definition(kind="code", name="Chosen", library_skills=["agent-notes"])
            )
        ),
    )
    none = store.create_agent(
        conn,
        store.parse_definition(
            json.dumps(definition(kind="code", name="None", library_skills=[]))
        ),
    )
    pipeline = store.create_agent(
        conn,
        store.parse_definition(json.dumps(definition(kind="machine", name="Pipe"))),
    )
    conn.executescript((default_source() / MIGRATION).read_text())
    assert _selection(conn, code.id) == list(DEFAULT_LIBRARY_SKILLS)
    # A selection that exists stays, also an empty one.
    assert _selection(conn, chosen.id) == ["agent-notes"]
    assert _selection(conn, none.id) == []
    assert _selection(conn, pipeline.id) is None
    # The changed definition is valid.
    got = store.get_agent(conn, code.id).definition
    assert got.library_skills == DEFAULT_LIBRARY_SKILLS


def test_the_revert_file_removes_the_field_and_the_setting(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, default_source())
    code = store.create_agent(
        conn,
        store.parse_definition(
            json.dumps(definition(kind="code", library_skills=["agent-notes"]))
        ),
    )
    pipe = store.create_agent(
        conn,
        store.parse_definition(json.dumps(definition(kind="machine", name="Pipe"))),
    )
    conn.execute(
        "INSERT INTO app_settings (key, value, updated_at) VALUES "
        "('library_skills_default', '[\"agent-notes\"]', 't')"
    )
    conn.executescript(REVERT.read_text())
    for agent_id in (code.id, pipe.id):
        row = conn.execute(
            "SELECT json_type(definition, '$.library_skills') FROM agent_versions "
            "WHERE agent_id = ?",
            (agent_id,),
        ).fetchone()
        assert row[0] is None
    assert (
        conn.execute(
            "SELECT 1 FROM app_settings WHERE key = 'library_skills_default'"
        ).fetchone()
        is None
    )
    assert (
        conn.execute(
            "SELECT 1 FROM schema_migrations WHERE version = 20261202120832"
        ).fetchone()
        is None
    )
