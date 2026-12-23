"""The turn rows of the removed code harness (TASK-71, TASK-255.4).

A **turn row** is an invocation row that the code harness wrote for one
turn of its own work. No harness writes such a row now. The old rows of a
stored code agent stay in the table ``invocations``. The router recovery
and the reads of invocation results skip them with ``TURN_SOURCE_LIKE``.
"""

from __future__ import annotations

# The SQL ``LIKE`` pattern of the source of a turn row (``wake:chat``).
TURN_SOURCE_LIKE = "wake:%"
