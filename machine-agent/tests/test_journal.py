"""TASK-210.24: the journal of the machine gets the level of each log line."""

from __future__ import annotations

import logging
import sys

import pytest

from hagent_agent.__main__ import JournalFormatter


@pytest.mark.parametrize(
    ("level", "prefix"),
    [
        (logging.DEBUG, "<7>"),
        (logging.INFO, "<6>"),
        (logging.WARNING, "<4>"),
        (logging.ERROR, "<3>"),
        (logging.CRITICAL, "<3>"),
    ],
)
def test_each_line_has_the_level_of_the_journal(level: int, prefix: str) -> None:
    try:
        raise ValueError("bad")  # noqa: TRY301 - the test needs a traceback
    except ValueError:
        info = sys.exc_info()
    record = logging.LogRecord("a", level, __file__, 1, "one\ntwo", None, info)
    lines = JournalFormatter("%(message)s").format(record).split("\n")
    assert len(lines) > 3
    assert all(line.startswith(prefix) for line in lines)
