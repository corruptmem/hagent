"""Merge waiting event and schedule invocations into one (task-57).

In mode ``queued``, the router merges waiting invocations of one agent with
a mergeable source into one invocation (design section 9.6). This module
holds the pure merge of the caller data. The router decides when to merge.

Terms:

- **Head**: the invocation that answers. It keeps its source, its caller
  metadata and its own data keys.
- **Merged-away invocation**: an invocation that the head absorbs. It ends
  with the status ``coalesced`` and no model call.

The merged data keeps the shape of a single event or schedule invocation,
so that a rule that reads ``data.changes`` or ``data.schedule`` still
works. The merge adds these keys (``docs/api.md``, "Event and schedule
data"):

- ``changes`` and ``events``: the entries of every part, in the order of
  arrival. Each entry gets ``subscription_id``. Each state change gets
  ``latest``: true for the last change of its entity.
- ``count``: the sum of the counts of the event parts.
- ``latest``: the new state of each entity, from its last change.
- ``subscriptions``: each subscription that delivered a part.
- ``schedules``: each schedule that fired, in order, with its ``data``.
- ``coalesced``: ``invocation_ids`` (the merged-away invocations, in
  order), ``sources`` and ``omitted`` (entries that the size limit
  dropped).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from hagent_app.router.models import InvocationRequest

# The sources that a definition can mark as mergeable.
MERGEABLE_SOURCES = frozenset({"event", "schedule"})
# The reserved key of the merge metadata in the caller data.
COALESCED_KEY = "coalesced"
# The most ``changes`` (and ``events``) entries of one merged invocation.
# The limit keeps the last change of each entity; it drops the oldest other
# entries first. ``count`` and ``latest`` stay complete.
MAX_ENTRIES = 100


def merge(
    head: InvocationRequest, other: InvocationRequest, other_id: str
) -> InvocationRequest:
    """The request of ``head`` with the data of ``other`` merged in.

    ``head`` can be the result of an earlier merge. Both requests belong to
    the same agent; the router checks the sources.
    """
    data = _shaped(head)
    part = _shaped(other)
    for key in ("changes", "events"):
        if key in part:
            data[key] = [*data.get(key, []), *part[key]]
    if "count" in part:
        data["count"] = int(data.get("count") or 0) + int(part["count"])
    for sub in part["subscriptions"]:
        if all(s.get("id") != sub.get("id") for s in data["subscriptions"]):
            data["subscriptions"].append(sub)
    data["schedules"] += part["schedules"]
    meta, more = data[COALESCED_KEY], part[COALESCED_KEY]
    # ``other`` can hold earlier merges too (after a restart).
    meta["invocation_ids"] += [other_id, *more["invocation_ids"]]
    meta["sources"] += [s for s in more["sources"] if s not in meta["sources"]]
    meta["omitted"] += more["omitted"]
    _finish(data)
    return replace(head, data=data)


def _shaped(request: InvocationRequest) -> dict[str, Any]:
    """A copy of the data of ``request`` in the merged shape."""
    if COALESCED_KEY in request.data:
        return _copy(request.data)
    return _start(request)


def _copy(data: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(data)
    out.setdefault("subscriptions", [])
    out.setdefault("schedules", [])
    for key in ("changes", "events", "subscriptions", "schedules"):
        if key in out:
            out[key] = [dict(e) for e in out[key]]
    meta = dict(out[COALESCED_KEY])
    meta["invocation_ids"] = list(meta.get("invocation_ids") or [])
    meta["sources"] = list(meta.get("sources") or [])
    meta["omitted"] = int(meta.get("omitted") or 0)
    out[COALESCED_KEY] = meta
    return out


def _start(head: InvocationRequest) -> dict[str, Any]:
    """The data of the head in the merged shape, before the first merge."""
    data: dict[str, Any] = {
        k: v for k, v in head.data.items() if k not in {"changes", "events", "count"}
    }
    data.setdefault("subscriptions", [])
    data.setdefault("schedules", [])
    data[COALESCED_KEY] = {
        "invocation_ids": [],
        "sources": [head.source],
        "omitted": 0,
    }
    _add(data, head)
    return data


def _add(data: dict[str, Any], part: InvocationRequest) -> None:
    """Append the entries of one part to the merged data."""
    raw = part.data
    if part.source == "event":
        sub = raw.get("subscription")
        sub_id = sub.get("id") if isinstance(sub, Mapping) else None
        if isinstance(sub, Mapping) and all(
            s.get("id") != sub_id for s in data["subscriptions"]
        ):
            data["subscriptions"].append(dict(sub))
        for key in ("changes", "events"):
            entries = raw.get(key)
            if isinstance(entries, list):
                data.setdefault(key, [])
                data[key] += [
                    {**e, "subscription_id": sub_id}
                    for e in entries
                    if isinstance(e, Mapping)
                ]
        count = raw.get("count")
        if not isinstance(count, int):
            count = len(raw.get("changes") or raw.get("events") or [])
        data["count"] = int(data.get("count") or 0) + count
    elif part.source == "schedule":
        schedule = raw.get("schedule")
        if isinstance(schedule, Mapping):
            entry = dict(schedule)
            if "data" in raw:
                entry["data"] = raw["data"]
            data["schedules"].append(entry)


def _finish(data: dict[str, Any]) -> None:
    """Mark the last change of each entity, then apply the size limit."""
    changes: list[dict[str, Any]] = data.get("changes") or []
    last: dict[Any, int] = {}
    for index, entry in enumerate(changes):
        last[entry.get("entity_id")] = index
    keep_last = set(last.values())
    data_latest: dict[str, Any] = {}
    for index, entry in enumerate(changes):
        entry["latest"] = index in keep_last
        if entry["latest"] and isinstance(entry.get("entity_id"), str):
            data_latest[entry["entity_id"]] = entry.get("new_state")
    if "changes" in data:
        data["latest"] = data_latest
        data["changes"] = _cut(data, changes, keep_last)
    if "events" in data:
        data["events"] = _cut(data, data["events"], set())


def _cut(
    data: dict[str, Any], entries: list[dict[str, Any]], keep: set[int]
) -> list[dict[str, Any]]:
    """Drop the oldest entries past ``MAX_ENTRIES``, except ``keep``."""
    extra = len(entries) - MAX_ENTRIES
    if extra <= 0:
        return entries
    dropped: set[int] = set()
    for index in range(len(entries)):
        if len(dropped) >= extra:
            break
        if index not in keep:
            dropped.add(index)
    data[COALESCED_KEY]["omitted"] += len(dropped)
    return [e for i, e in enumerate(entries) if i not in dropped]


__all__ = ["COALESCED_KEY", "MAX_ENTRIES", "MERGEABLE_SOURCES", "merge"]
