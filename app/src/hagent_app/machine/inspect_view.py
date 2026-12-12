"""The inspect view of the machine harness (TASK-210.16, TASK-243).

The trace of an invocation of a machine agent shows the inbox item of the
invocation (``machine/inbox.py``). The app binds the view to the inspect
component and to the manage component (``harness/views.py``).
"""

from __future__ import annotations

import sqlite3
from typing import Any

from hagent_app.harness.views import TraceView
from hagent_app.machine import inbox


class MachineTraceView(TraceView):
    """The inspect view of the machine harness. See the module text."""

    def inbox_items(
        self, conn: sqlite3.Connection, invocation_id: str
    ) -> list[dict[str, Any]]:
        item = inbox.item_of_invocation(conn, invocation_id)
        return [] if item is None else [item.to_json()]
