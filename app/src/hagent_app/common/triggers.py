"""The merge of further fires of one conversation trigger (TASK-160).

The code wake and the router (a waiting review of a pipeline agent) merge
a further fire of the same conversation trigger into the waiting entry.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# The most changes or events that the entry of one event trigger keeps: the
# newest ones (TASK-160).
MAX_TRIGGER_CHANGES = 10


def merge_trigger(mine: Mapping[str, Any], data: Mapping[str, Any]) -> dict[str, Any]:
    """Merge a further fire ``data`` of one conversation trigger into the
    block ``mine``: the first due time stays, the counts add up, and the
    newest ``MAX_TRIGGER_CHANGES`` changes or events stay. The code wake
    and the router (a waiting review of a pipeline agent) use it."""
    merged = {**mine, **{k: v for k, v in data.items() if k != "due_at"}}
    merged["due_at"] = mine.get("due_at", data.get("due_at"))
    merged["missed_count"] = int(mine.get("missed_count", 1)) + int(
        data.get("missed_count", 1)
    )
    for name in ("changes", "events"):
        if name in mine or name in data:
            merged[name] = [*(mine.get(name) or ()), *(data.get(name) or ())]
    if "count" in mine or "count" in data:
        merged["count"] = int(mine.get("count", 0)) + int(data.get("count", 0))
    return clip_changes(merged)


def clip_changes(data: dict[str, Any]) -> dict[str, Any]:
    """Keep the newest ``MAX_TRIGGER_CHANGES`` changes or events."""
    for name in ("changes", "events"):
        items = data.get(name)
        if isinstance(items, list) and len(items) > MAX_TRIGGER_CHANGES:
            data[name] = items[-MAX_TRIGGER_CHANGES:]
    return data
