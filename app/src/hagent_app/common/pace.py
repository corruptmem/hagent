"""The adaptive batch size of the background prunes (TASK-66.16, TASK-243).

A prune deletes rows in short batches, so that other database work does
not wait for it. The pacer (``Pace``) holds the size of the next batch:
it gets smaller when a batch takes more than ``TARGET_BATCH_MS``, and
larger when it takes less than a quarter of it. The pipeline retention
(``pipeline/retention.py``) and the store prune (``knowledge/prune.py``)
use it.
"""

from __future__ import annotations

from dataclasses import dataclass

# The time of one batch that the pacer aims at.
TARGET_BATCH_MS = 100.0
# The least pause between two batches.
PAUSE_SECONDS = 0.05
# The rows of the first batch of the small-row tables, and the bounds.
ROW_BATCH = 500
MIN_ROW_BATCH = 20
MAX_ROW_BATCH = 2000


@dataclass(slots=True)
class Pace:
    """The adaptive size of the batches of one kind."""

    size: int
    low: int
    high: int

    def adapt(self, ms: float) -> None:
        """Halve the size after a slow batch, double it after a fast one."""
        if ms > TARGET_BATCH_MS:
            self.size = max(self.low, self.size // 2)
        elif ms < TARGET_BATCH_MS / 4:
            self.size = min(self.high, self.size * 2)
