"""The inspect views of a harness (TASK-243).

The inspect routes (``inspection/``) show the invocations, the traces and
the cost of every agent. Some rows belong to one harness only: the machine
harness keeps an inbox item for each invocation of a machine agent
(TASK-210.16).

The surface does not import a harness module. So each harness gives one
``TraceView``, and the app binds the views to the inspect component.
``TraceView`` has a no-op default.
"""

from __future__ import annotations

import sqlite3
from typing import Any


class TraceView:
    """The part of the inspect views that one harness adds."""

    def inbox_items(
        self, conn: sqlite3.Connection, invocation_id: str
    ) -> list[dict[str, Any]]:
        """The inbox items of the invocation, as JSON."""
        return []
