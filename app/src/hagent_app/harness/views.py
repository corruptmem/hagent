"""The inspect views of a harness (TASK-243).

The inspect routes (``inspection/``) and the manage tools (``manage/``)
show the invocations, the traces and the cost of every agent. Some rows
and some traces belong to one harness only:

- the code harness writes turn rows (``harness/turns.py``) and runs a
  cache compaction with no invocation row (TASK-71, TASK-99, TASK-101);
- the machine harness keeps an inbox item for each invocation of a machine
  agent (TASK-210.16).

The surface does not import a harness module. So each harness gives one
``TraceView``, and the app binds the views to the inspect component and to
the manage component. ``TraceView`` has no-op defaults: a harness changes
only the parts that it has.
"""

from __future__ import annotations

import sqlite3
from typing import Any


class TraceView:
    """The part of the inspect views that one harness adds.

    ``id_pattern`` is a regular expression of the IDs of the traces that
    the harness serves with an ID that is not a plain invocation ID, or an
    empty text. The trace route accepts these IDs too.
    """

    id_pattern: str = ""

    def annotate(self, conn: sqlite3.Connection, items: list[dict[str, Any]]) -> None:
        """Add the data of the harness to the listed invocations ``items``,
        in place."""

    def turns(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        invocation: dict[str, Any],
        calls: list[dict[str, Any]],
        audit: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """The trace turns that the harness adds to the trace of the
        invocation row ``row``. ``invocation`` is the annotated invocation,
        ``calls`` its provider calls and ``audit`` its audit rows."""
        return []

    def trace(
        self, conn: sqlite3.Connection, invocation_id: str
    ) -> dict[str, Any] | None:
        """The trace of a run of the harness that has no invocation row,
        or ``None``."""
        return None

    def pruned(
        self, conn: sqlite3.Connection, invocation_id: str
    ) -> dict[str, Any] | None:
        """The pruned state of a run of the harness that the retention
        deleted, or ``None``."""
        return None

    def inbox_items(
        self, conn: sqlite3.Connection, invocation_id: str
    ) -> list[dict[str, Any]]:
        """The inbox items of the invocation, as JSON."""
        return []
