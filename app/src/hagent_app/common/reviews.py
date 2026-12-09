"""The review convention of invocations (task-59, ADR 2026-11-24 "Make
reviews a convention").

A review is an invocation whose data has ``review.reason``. The router, the
scheduler, the chat and each harness read it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

# Reviews (task-59, ADR 2026-11-24 "Make reviews a convention"). The source
# ``review`` is a conversation delivery of a trigger (TASK-160; before it,
# the minimum wake-up); ``system`` is an invocation that the app makes, such
# as the review after a change of instructions.
WAKE_UP_SOURCE = "review"
# The review reason of a trigger with ``deliver = "conversation"``. The
# review block holds the trigger block under ``trigger`` (TASK-160).
TRIGGER_REVIEW = "trigger"
SYSTEM_SOURCE = "system"
# The key of the review block in the caller data (task-59). A review is a
# convention: an invocation whose data has ``review.reason``.
REVIEW_KEY = "review"
# The sources whose ``data.review`` only the app writes. The scheduler puts
# the schedule data of the agent under ``data.data``, so an agent cannot
# write ``data.review`` of a schedule invocation either.
REVIEW_SOURCES = frozenset({WAKE_UP_SOURCE, SYSTEM_SOURCE, "schedule"})


def review_reason(source: str, data: Mapping[str, Any]) -> str | None:
    """The reason of a review invocation, or ``None`` (task-59).

    A review is an invocation of a source of ``REVIEW_SOURCES`` whose data
    has ``review.reason``. The source ``review`` is always a review, also
    when an old queued row has no reason: it reads as the old minimum
    wake-up (``wake_up``).
    """
    if source not in REVIEW_SOURCES:
        return None
    review = data.get(REVIEW_KEY)
    if isinstance(review, Mapping) and isinstance(review.get("reason"), str):
        return str(review["reason"])
    return "wake_up" if source == WAKE_UP_SOURCE else None


# The review reason of the review after a change of instructions.
REVIEW_REASON = "instructions_changed"


def review_epoch(data: Mapping[str, Any]) -> int | None:
    """The epoch of a review invocation after a change of instructions."""
    review = data.get("review")
    if not isinstance(review, Mapping) or review.get("reason") != REVIEW_REASON:
        return None
    epoch = review.get("epoch")
    return epoch if isinstance(epoch, int) else None


@dataclass(frozen=True, slots=True)
class FollowUp:
    """An invocation that the router submits after the turn's job ends.

    The router submits it when the lane has freed the job, so that it never
    cancels or waits for the turn that asked for it (design section 13.1).
    """

    source: str
    data: Mapping[str, Any] = field(default_factory=dict)
    caller: Mapping[str, Any] = field(default_factory=dict)
