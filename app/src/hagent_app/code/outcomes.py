"""The outcome records of the goal verifier and the trajectory judge
(TASK-224, TASK-172 finding, follow-up 4).

A **goal outcome** is one row of ``code_goal_outcomes``:

- a verdict of the goal verifier on a claim (``GoalState._judge``):
  ``accepted``, ``rejected``, or ``failed`` (the judge model gave no
  verdict, or the turn had no judge model);
- a review of the trajectory judge (``TrajectoryJudge.on_verdict``):
  ``steer`` or ``all_good``.

Each row holds the invocation ID of the turn, the provider and the model of
the turn (``models.chat`` of the turn, after a message model) and the time.
It holds no agent ID: the usage block reads the rows as an aggregate over
all agents (``providers/usage.py``). The code retention deletes the rows
of a turn with the turn (``code/retention.py``).

The turn runner makes one ``OutcomeRecorder`` for each turn. The verifier
and the judge add rows to it in memory: the judge calls ``on_verdict``
from its background task, and that callback is not async. The runner
writes the rows in one database step after the run (``save``). A stop of
the app during a turn loses the rows of that turn. The figures are an
aggregate, so that is acceptable.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from pydantic_ai_harness.trajectory_judge import Steer, TrajectoryVerdict

type OutcomeKind = Literal["accepted", "rejected", "failed", "steer", "all_good"]

# The verdict kinds of the goal verifier and the review kinds of the
# trajectory judge.
VERIFIER_KINDS: tuple[OutcomeKind, ...] = ("accepted", "rejected", "failed")
JUDGE_KINDS: tuple[OutcomeKind, ...] = ("steer", "all_good")
# A runaway limit: the rows that one turn keeps. The judge reviews a turn
# after each 10 requests, and the verifier judges at most one claim after
# each rejection.
MAX_ROWS = 1000

INSERT_SQL = (
    "INSERT INTO code_goal_outcomes (invocation_id, provider, model, kind, at)"
    " VALUES (?, ?, ?, ?, ?)"
)


@dataclass(slots=True)
class OutcomeRecorder:
    """The goal outcomes of one turn, in memory until ``save``."""

    invocation_id: str
    provider: str
    model: str
    now: Callable[[], datetime]
    rows: list[tuple[OutcomeKind, str]] = field(
        default_factory=list[tuple[OutcomeKind, str]]
    )

    def add(self, kind: OutcomeKind) -> None:
        """Add one outcome at the current time."""
        if len(self.rows) < MAX_ROWS:
            self.rows.append((kind, self.now().isoformat()))

    def judge_verdict(self, verdict: TrajectoryVerdict) -> None:
        """The ``on_verdict`` callback of the trajectory judge."""
        self.add("steer" if isinstance(verdict, Steer) else "all_good")

    def take(self) -> list[tuple[str, str, str, str, str]]:
        """The rows to write, and an empty list after them: a second save
        writes no row twice."""
        rows: list[tuple[str, str, str, str, str]] = [
            (self.invocation_id, self.provider, self.model, kind, at)
            for kind, at in self.rows
        ]
        self.rows.clear()
        return rows


def write_rows(
    conn: sqlite3.Connection, rows: list[tuple[str, str, str, str, str]]
) -> None:
    """Insert the rows of ``OutcomeRecorder.take``."""
    if rows:
        conn.executemany(INSERT_SQL, rows)
