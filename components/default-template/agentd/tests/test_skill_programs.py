"""The programs of the skills, with a small program in the place of hagent-cli."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_cli.settings import SKILLS

ENTITY = "sensor.tank"
CLI = """#!{python}
import json, sys, time
from pathlib import Path
here = Path(__file__).parent
if sys.argv[1:3] == ["ha", "send-commands"]:
    print((here / "stream").read_text(), end="", flush=True)
    time.sleep(float((here / "open").read_text()))
    sys.exit(int((here / "status").read_text()))
elif sys.argv[1:3] == ["ha", "get-state"]:
    sys.exit(int((here / "look").read_text()))
else:
    with (here / "calls").open("a") as calls:
        calls.write(json.dumps(sys.argv[1:]) + "\\n")
"""


def _run(
    folder: Path,
    *events: dict[str, Any],
    look: int = 0,
    stays_open: bool = False,
    status: int = 0,
) -> list[str]:
    """Run ``level.py`` with the events of the channel. The names of the items that it
    added in ``folder`` so far."""
    cli = folder / "cli"
    cli.write_text(CLI.format(python=sys.executable))
    cli.chmod(0o755)
    lines: list[dict[str, Any]] = [{"id": 1, "type": "result", "success": True}]
    lines += [{"id": 1, "type": "event", "event": event} for event in events]
    (folder / "stream").write_text("".join(json.dumps(x) + "\n" for x in lines))
    (folder / "look").write_text(str(look))
    (folder / "status").write_text(str(status))
    (folder / "open").write_text("60" if stays_open else "0")
    text = (SKILLS / "own-code/level.py").read_text()
    text = text.replace("/hagent/bin/hagent-cli", str(cli))
    text = text.replace("LOOK_AGAIN_SECONDS = 60", "LOOK_AGAIN_SECONDS = 0")
    (folder / "level.py").write_text(text)
    command = [sys.executable, "level.py", ENTITY, "20", "30"]
    done = subprocess.run(  # noqa: S603 - our own program
        command, cwd=folder, capture_output=True, text=True, timeout=30, check=False
    )
    assert done.returncode == 1, done.stderr
    assert "Traceback" not in done.stderr
    calls = folder / "calls"
    if not calls.exists():
        return []
    return [json.loads(line)[2] for line in calls.read_text().splitlines()]


def _is(state: str) -> dict[str, Any]:
    """hagent sends the first states and each change in this form (``ha_routes.py``)."""
    return {"a": {ENTITY: {"s": state, "a": {}, "lc": 1.0}}}


def test_the_watcher_tells_one_time_that_the_level_is_low(tmp_path: Path) -> None:
    assert _run(tmp_path, _is("50"), _is("25"), _is("unavailable"), _is("31")) == []
    # 12 and 25 are one low level: only 31 ends it.
    low = _run(tmp_path, _is("50"), _is("15"), _is("12"), _is("25"), _is("10"))
    assert low == ["level-low"]
    # A new start does not tell it again.
    assert _run(tmp_path, _is("11")) == ["level-low"]
    assert _run(tmp_path, _is("31"), _is("9")) == ["level-low", "level-low"]


@pytest.mark.parametrize(
    "events", [({"a": {}},), (_is("50"), {"r": [ENTITY]})], ids=["missing", "removed"]
)
def test_the_watcher_tells_one_time_that_the_entity_is_gone(
    tmp_path: Path, events: tuple[dict[str, Any], ...]
) -> None:
    # The stream stays open: the program must end all the same.
    assert _run(tmp_path, *events[-1:], look=10, stays_open=True) == []
    assert _run(tmp_path, *events, look=0, stays_open=True) == []
    assert _run(tmp_path, *events, look=5, stays_open=True) == ["level-lost"]
    assert _run(tmp_path, *events[-1:], look=5, stays_open=True) == ["level-lost"]


def test_the_watcher_tells_that_it_has_no_right(tmp_path: Path) -> None:
    # 3: hagent is away. 6: the scope has no read right, so no event comes.
    assert _run(tmp_path, status=3, look=3) == []
    assert _run(tmp_path, status=6, look=6) == ["level-lost"]
