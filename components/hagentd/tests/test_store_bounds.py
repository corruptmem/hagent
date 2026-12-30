"""Check the storage inventory against the installed schema."""

import re
from pathlib import Path

from hagent_app.storage import connect, migrate

ROOT = Path(__file__).resolve().parents[3]
DESIGN = ROOT / "docs" / "design-machine.md"
APP = ROOT / "components" / "hagentd" / "src" / "hagent_app"


def test_agent_stores_have_bounds_and_deletion_rules() -> None:
    conn = connect(":memory:")
    try:
        migrate(conn)
        owned = {
            name
            for (name,) in conn.execute(
                "SELECT name FROM sqlite_schema s WHERE type='table' AND EXISTS"
                " (SELECT 1 FROM pragma_table_info(s.name) WHERE name='agent_id')"
            )
        }
    finally:
        conn.close()
    section = DESIGN.read_text().partition("### Store bounds")[2].partition("\n## ")[0]
    listed = set()
    for line in section.splitlines():
        if not line.startswith("| `"):
            continue
        table, row, total, cleanup, writer = (
            v.strip() for v in line.strip("|").split("|")
        )
        paths = re.findall(r"`([^`]+\.py)`", writer)
        assert all((row, total, cleanup, paths)), table
        for path in paths:
            assert (APP / path).is_file(), (table, path)
        assert table not in listed
        listed.add(table)
    assert owned
    assert not {f"`{name}`" for name in owned} - listed
