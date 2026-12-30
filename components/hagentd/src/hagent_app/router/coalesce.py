"""Merge waiting event and schedule invocations into one (task-57).

The router merges waiting invocations of one agent that
have the same **merge key** (design section 9.6). The merge key is the
source and the trigger ID (``event`` or ``schedule``). So parts of one
trigger merge, and two triggers never merge. The data keys keep the names
before TASK-160 (``subscription`` and ``schedule``). This module holds the
merge key and the pure merge of the caller data. The router decides when to
merge.

Terms:

- **Head**: the invocation that answers. It keeps its source, its caller
  metadata and its own data keys (``subscription`` or ``schedule``).
- **Part**: an invocation that merges into a head. It ends with the head
  (status ``coalesced``) and makes no model call.

The merged data keeps the shape of a single invocation of the same source,
so that a rule that reads ``data.changes`` or ``data.schedule`` still
works. The merge changes or adds these keys (``docs/api.md``, "Event and
schedule data"):

- ``changes`` and ``events`` (``event``): the entries of every part, in
  the order of arrival, at most ``max_changes`` each. Each state change
  gets ``latest``: true for the last change of its entity.
- ``count`` (``event``): the sum of the counts of the parts.
- ``latest`` (``event``): the new state of each entity, from its last
  change.
- ``schedules`` (``schedule``): each fire, in order, at most
  ``MAX_SCHEDULES``.
- ``coalesced``: ``count`` (the parts) and ``omitted`` (entries that a
  limit dropped).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from hagent_app.router.models import InvocationRequest

# The sources that merge, and the caller key
# that names the subscription or the schedule of each one.
KEY_FIELDS = {"event": "subscription_id", "schedule": "schedule_id"}
MERGEABLE_SOURCES = frozenset(KEY_FIELDS)
# The reserved key of the merge metadata in the caller data.
COALESCED_KEY = "coalesced"
# The most ``changes`` (or ``events``) entries of one merged invocation.
MAX_CHANGES = 100
# The most fires in ``schedules``. The newest ones stay.
MAX_SCHEDULES = 20

type MergeKey = tuple[str, str]


def merge_key(request: InvocationRequest) -> MergeKey | None:
    """The merge key of ``request``, or None if it cannot merge.

    A review (``data.review``, task-59) never merges: each review runs on
    its own, also a fire of a schedule with ``review: true``.
    """
    field = KEY_FIELDS.get(request.source)
    if field is None or request.conversation_id or request.review is not None:
        return None
    ident = request.caller.get(field)
    if not isinstance(ident, str) or not ident:
        return None
    return request.source, ident


def merge(
    head: InvocationRequest,
    part: InvocationRequest,
    *,
    max_changes: int = MAX_CHANGES,
) -> InvocationRequest:
    """The request of ``head`` with the data of ``part`` merged in.

    ``head`` can be the result of an earlier merge. Both requests have the
    same merge key; the router checks it.
    """
    data = _shaped(head)
    more = _shaped(part)
    meta = data[COALESCED_KEY]
    meta["count"] += 1 + more[COALESCED_KEY]["count"]
    meta["omitted"] += more[COALESCED_KEY]["omitted"]
    if head.source == "event":
        for key in ("changes", "events"):
            if key in more:
                data[key] = [*data.get(key, []), *more[key]]
        data["count"] = int(data.get("count") or 0) + int(more.get("count") or 0)
        if "latest" in more:
            data["latest"] = {**data.get("latest", {}), **more["latest"]}
        _mark_latest(data)
        for key in ("changes", "events"):
            if key in data:
                data[key] = _newest(data, data[key], max_changes)
    else:
        data["schedules"] = _newest(
            data, [*data["schedules"], *more["schedules"]], MAX_SCHEDULES
        )
    return replace(head, data=data)


def merged_count(request: InvocationRequest) -> int:
    """How many parts the data of ``request`` holds already."""
    meta = request.data.get(COALESCED_KEY)
    return int(meta.get("count") or 0) if isinstance(meta, Mapping) else 0


def _shaped(request: InvocationRequest) -> dict[str, Any]:
    """A copy of the data of ``request`` in the merged shape."""
    data = dict(request.data)
    for key in ("changes", "events", "schedules"):
        if isinstance(data.get(key), list):
            data[key] = [dict(e) for e in data[key] if isinstance(e, Mapping)]
    old = data.get(COALESCED_KEY)
    if isinstance(old, Mapping):
        data[COALESCED_KEY] = {
            "count": int(old.get("count") or 0),
            "omitted": int(old.get("omitted") or 0),
        }
        return data
    data[COALESCED_KEY] = {"count": 0, "omitted": 0}
    if request.source == "event":
        if not isinstance(data.get("count"), int):
            data["count"] = len(data.get("changes") or data.get("events") or [])
    else:
        schedule = data.get("schedule")
        entry = dict(schedule) if isinstance(schedule, Mapping) else {}
        if "data" in data:
            entry["data"] = data["data"]
        data["schedules"] = [entry]
    return data


def _mark_latest(data: dict[str, Any]) -> None:
    """Mark the last change of each entity and fill the ``latest`` map."""
    if "changes" not in data:
        return
    changes: list[dict[str, Any]] = data["changes"]
    last: dict[Any, int] = {}
    for index, entry in enumerate(changes):
        last[entry.get("entity_id")] = index
    keep = set(last.values())
    latest: dict[str, Any] = dict(data.get("latest") or {})
    for index, entry in enumerate(changes):
        entry["latest"] = index in keep
        if entry["latest"] and isinstance(entry.get("entity_id"), str):
            latest[entry["entity_id"]] = entry.get("new_state")
    data["latest"] = latest


def _newest(
    data: dict[str, Any], entries: list[dict[str, Any]], limit: int
) -> list[dict[str, Any]]:
    """Keep at most ``limit`` entries: the last change of each entity first,
    then the newest others. Count the dropped entries in ``omitted``."""
    extra = len(entries) - limit
    if extra <= 0:
        return entries
    ranked = sorted(
        range(len(entries)),
        key=lambda i: (bool(entries[i].get("latest")), i),
        reverse=True,
    )
    kept = set(ranked[:limit])
    data[COALESCED_KEY]["omitted"] += extra
    return [e for i, e in enumerate(entries) if i in kept]


__all__ = [
    "COALESCED_KEY",
    "MAX_CHANGES",
    "MAX_SCHEDULES",
    "MERGEABLE_SOURCES",
    "MergeKey",
    "merge",
    "merge_key",
]
