"""The start of the main session."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_cli.args import parse
from agent_cli.settings import INSTRUCTIONS
from agentd.__main__ import arguments


@pytest.mark.parametrize(
    ("named", "wanted"), [(None, None), ("own.md", "own.md"), ("gone.md", None)]
)
def test_the_main_session_starts_also_with_a_wrong_setting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    named: str | None,
    wanted: str | None,
) -> None:
    (tmp_path / "own.md").write_text("Mine.")
    monkeypatch.delenv("AGENTD_INSTRUCTIONS", raising=False)
    if named:
        monkeypatch.setenv("AGENTD_INSTRUCTIONS", str(tmp_path / named))
    options = parse(arguments())
    assert (options.open, options.inbox) == ("main", "default")
    # Its stdout is the journal, and that is no place for the text of a turn.
    assert "none" in arguments()
    assert options.default_reply is None
    assert options.instructions == (tmp_path / wanted if wanted else INSTRUCTIONS)
