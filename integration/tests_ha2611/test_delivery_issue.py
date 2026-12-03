"""Tests of the text of the approval delivery issue against HA Core 2026.11.1
(TASK-138). The tests in tests/ cover the link and the issue registry."""

from __future__ import annotations

from custom_components.hagent.const import MAX_PROBLEM_CHARS
from custom_components.hagent.runtime import delivery_issue_id, problem_lines


def test_problem_lines_are_code_text() -> None:
    text = problem_lines(["one", "a `b`\n## c", "x" * (MAX_PROBLEM_CHARS + 50)])
    lines = text.split("\n")
    assert lines[0] == "- `one`"
    assert lines[1] == "- `a 'b' ## c`"
    assert lines[2] == f"- `{'x' * MAX_PROBLEM_CHARS}`"


def test_the_issue_id_names_the_entry() -> None:
    assert delivery_issue_id("e1") == "approval_delivery_e1"
