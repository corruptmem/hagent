"""The value of a to-do list (TASK-272).

The value is a list of **items**. An item has the fields ``uid``, ``summary``,
``status``, ``due``, ``description`` and ``completed``. The app makes the ``uid`` of
each item. ``completed`` is the time when the item got the status ``completed``.

A change of an input list is one **operation** (``op``): ``create``, ``update``,
``delete`` or ``move``. So a change of one item never touches another item. Only the
agent has the operation ``replace``: it writes the full list, and the caller checks
before that nobody changed the list since the agent read it.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from hagent_app.entities import times
from hagent_app.entities.fields import FieldError, is_text, one_of, patch

STATUSES = ("needs_action", "completed")
MAX_ITEMS = 200
MAX_SUMMARY_CHARS = 255
MAX_DESCRIPTION_CHARS = 1000
MAX_UID_CHARS = 64
MAX_BYTES = 64 * 1024
# The fields that a person or the agent can set.
FIELDS = ("summary", "status", "due", "description")

type Item = dict[str, Any]


@dataclass(frozen=True, slots=True)
class Done:
    """The result of an operation: the new list, and the fields that the inbox item
    gets."""

    items: list[Item]
    item: Mapping[str, Any] = field(default_factory=dict)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _text(name: str, value: Any, low: int, high: int) -> str:
    if (
        not isinstance(value, str)
        or not low <= len(value) <= high
        or not is_text(value)
    ):
        msg = f"{name} must be a text of {low} to {high} characters"
        raise FieldError(msg)
    return str(value)


def _due(value: Any) -> str:
    found = times.parse_date(value) or times.parse_moment(value)
    if found is None:
        msg = f"due must be {times.DATE_FORM} or {times.MOMENT_FORM}"
        raise FieldError(msg)
    return found


def _checked(name: str, value: Any) -> Any:
    if name == "summary":
        return _text(name, value, 1, MAX_SUMMARY_CHARS)
    if name == "status":
        return one_of(name, value, STATUSES)
    if value is None:
        return None
    if name == "due":
        return _due(value)
    return _text(name, value, 0, MAX_DESCRIPTION_CHARS) or None


def _new_item(data: Any, uid: str, *, extra: Sequence[str] = ()) -> Item:
    new = patch(data, [*FIELDS, *extra])
    if "summary" not in new:
        msg = "an item needs a summary"
        raise FieldError(msg)
    item = {"uid": uid, "summary": "", "status": STATUSES[0], "due": None}
    item |= {"description": None, "completed": None}
    return item | {k: _checked(k, new[k]) for k in FIELDS if k in new}


def _bounded(items: list[Item]) -> list[Item]:
    if len(items) > MAX_ITEMS:
        msg = f"the list has at most {MAX_ITEMS} items"
        raise FieldError(msg)
    if len(json.dumps(items, ensure_ascii=False).encode()) > MAX_BYTES:
        msg = f"the list has at most {MAX_BYTES} bytes as JSON"
        raise FieldError(msg)
    return items


def _completed(item: Item, before: Item | None = None) -> Item:
    """``item`` with the time of its completion."""
    if item["status"] != "completed":
        return {**item, "completed": None}
    if before is not None and before["status"] == "completed":
        return {**item, "completed": before["completed"]}
    return {**item, "completed": _now()}


def _index(items: Sequence[Item], uid: Any) -> int:
    for at, item in enumerate(items):
        if item["uid"] == uid:
            return at
    msg = f"the list has no item with the uid {str(uid)[:MAX_UID_CHARS]!r}"
    raise FieldError(msg)


def _need(features: Sequence[str] | None, *names: str) -> None:
    for name in names:
        if features is not None and name not in features:
            msg = f"this list does not permit {name}"
            raise FieldError(msg)


def _need_fields(features: Sequence[str] | None, new: Mapping[str, Any]) -> None:
    due = new.get("due")
    if due is not None:
        _need(features, "due_date" if times.parse_date(due) else "due_datetime")
    if new.get("description") is not None:
        _need(features, "description")


def _replace(items: Sequence[Item], data: Any) -> Done:
    if not isinstance(data, list):
        msg = "the value is the full list of items"
        raise FieldError(msg)
    old = {i["uid"]: i for i in items}
    new: list[Item] = []
    for entry in data[: MAX_ITEMS + 1]:
        if not isinstance(entry, dict):
            msg = "each item is an object"
            raise FieldError(msg)
        # An item of a read has these two. The app keeps its own ones.
        uid = entry.get("uid")
        rest = {k: v for k, v in entry.items() if k not in {"uid", "completed"}}
        before = None if uid is None else old.pop(uid if type(uid) is str else "", None)
        if uid is not None and before is None:
            msg = "a uid must be of an item of the list, and it stands there one time"
            raise FieldError(msg)
        item = _new_item(rest, uuid4().hex if before is None else before["uid"])
        new.append(_completed(item, before))
    return Done(new)


def apply(items: Sequence[Item], change: Any, features: Sequence[str] | None) -> Done:
    """The list after the operation ``change``. ``features`` are the features that
    the writer has. ``None``: the agent, which can do everything."""
    op = change.get("op") if isinstance(change, dict) else None
    fields = {
        "create": ("item",),
        "update": ("uid", "changes"),
        "delete": ("uids",),
        "move": ("uid", "previous_uid"),
        **({"replace": ("items",)} if features is None else {}),
    }
    if not isinstance(change, dict) or not isinstance(op, str) or op not in fields:
        msg = f"op must be one of: {', '.join(fields)}"
        raise FieldError(msg)
    if set(change) != {"op", *fields[op]}:
        msg = f"the operation {op} has the fields: op, {', '.join(fields[op])}"
        raise FieldError(msg)
    if op != "replace":
        _need(features, op)
    new = list(items)
    match op:
        case "create":
            item = _completed(_new_item(change["item"], uuid4().hex))
            _need_fields(features, item)
            done = Done([*new, item], {"op": op, "item": item})
        case "update":
            at = _index(new, change["uid"])
            fresh = patch(change["changes"], FIELDS)
            fresh = {k: _checked(k, v) for k, v in fresh.items()}
            _need_fields(features, fresh)
            before = new[at]
            new[at] = item = _completed({**before, **fresh}, before)
            changes = {k: v for k, v in item.items() if v != before[k]}
            done = Done(new, {"op": op, "item": item, "changes": changes})
        case "delete":
            uids = change["uids"]
            if not isinstance(uids, list) or not uids:
                msg = "uids is a list of one or more uids"
                raise FieldError(msg)
            gone = {_index(new, uid) for uid in uids[: MAX_ITEMS + 1]}
            left = [i for at, i in enumerate(new) if at not in gone]
            done = Done(left, {"op": op, "items": [new[at] for at in sorted(gone)]})
        case "move":
            item = new.pop(_index(new, change["uid"]))
            previous = change["previous_uid"]
            at = 0 if previous is None else _index(new, previous) + 1
            new.insert(at, item)
            done = Done(new, {"op": op, "item": item, "previous_uid": previous})
        case _:
            done = _replace(items, change["items"])
    return Done(_bounded(done.items), done.item)


def full(data: Any) -> list[Item]:
    """The full list of a read-only output in its stored form.

    An item with no ``uid`` gets one from its summary, so a second write of the same
    list is the same list."""
    if not isinstance(data, list):
        msg = "the value is a list of items"
        raise FieldError(msg)
    seen: Counter[str] = Counter()
    items: list[Item] = []
    for entry in data[: MAX_ITEMS + 1]:
        item = _new_item(entry, "", extra=("uid", "completed"))
        uid = entry.get("uid")
        if uid is None:
            seen[item["summary"]] += 1
            text = f"{seen[item['summary']]}:{item['summary']}"
            uid = hashlib.sha256(text.encode()).hexdigest()[:32]
        completed = entry.get("completed")
        if completed is not None:
            completed = times.parse_moment(completed)
            if completed is None or item["status"] != "completed":
                msg = f"completed is {times.MOMENT_FORM}, for a completed item"
                raise FieldError(msg)
        uid = _text("uid", uid, 1, MAX_UID_CHARS)
        items.append({**item, "uid": uid, "completed": completed})
    if len({i["uid"] for i in items}) != len(items):
        msg = "each uid must be unique"
        raise FieldError(msg)
    return _bounded(items)


def summary(items: Sequence[Item] | None) -> dict[str, int] | None:
    """The short form of a list for the write history."""
    if items is None:
        return None
    left = sum(i["status"] == STATUSES[0] for i in items)
    return {"items": len(items), "open": left}
