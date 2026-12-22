"""The front-end fixture of tool names holds each tool of the app (TASK-104).

The UI shows a tool call with a friendly name. A front-end test
(``frontend/src/toolNames.test.ts``) checks that each name of
``tool-names.json`` has an entry in ``frontend/src/toolNames.ts``. This test
keeps the fixture equal to the tools of the app, so that a new tool fails the
front-end test until the map names it.

The app names a tool with a dot (``ha.get_state``). The fixture holds the name
that a model sees (``ha__get_state``). The map in the UI reads both.
"""

from __future__ import annotations

import json
from pathlib import Path

from hagent_app.tools.executor import CODE_TOOL_NAMES
from helpers.tools import ALL_TOOLS

FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "frontend"
    / "src"
    / "test"
    / "fixtures"
    / "tool-names.json"
)


def test_frontend_tool_names_fixture_matches_the_tools() -> None:
    names = CODE_TOOL_NAMES | {t.name for t in ALL_TOOLS}
    expected = sorted(n.replace(".", "__") for n in names)
    assert json.loads(FIXTURE.read_text(encoding="utf-8")) == expected, (
        "update frontend/src/test/fixtures/tool-names.json and the friendly "
        f"names in frontend/src/toolNames.ts: {json.dumps(expected, indent=2)}"
    )
