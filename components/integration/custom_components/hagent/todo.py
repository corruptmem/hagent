"""The managed to-do lists of agents (TASK-272): an input that a person
changes, and an output that HA only shows.

The value is the full list. An action sends one operation for the items that
it changes, so that it never overwrites another item.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntity,
    TodoListEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .entity import (
    HagentConfigEntry,
    HagentInputEntity,
    HagentOutputEntity,
    ha_enum,
    setup_input_platform,
    setup_output_platform,
)
from .values import parse_date, parse_datetime, text, texts

MAX_DESCRIPTION_CHARS = 1000

FEATURES = {
    "create": TodoListEntityFeature.CREATE_TODO_ITEM,
    "update": TodoListEntityFeature.UPDATE_TODO_ITEM,
    "delete": TodoListEntityFeature.DELETE_TODO_ITEM,
    "move": TodoListEntityFeature.MOVE_TODO_ITEM,
    "due_date": TodoListEntityFeature.SET_DUE_DATE_ON_ITEM,
    "due_datetime": TodoListEntityFeature.SET_DUE_DATETIME_ON_ITEM,
    "description": TodoListEntityFeature.SET_DESCRIPTION_ON_ITEM,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a to-do list for each managed to-do input and to-do output."""
    setup_input_platform(hass, entry, async_add_entities, "todo", HagentInputTodo)
    setup_output_platform(hass, entry, async_add_entities, "todo", HagentOutputTodo)


def todo_items(value: Any) -> list[TodoItem] | None:
    """The items of a list value. An item with no ``uid`` or no summary, and
    a second item with the same ``uid``, do not count."""
    if not isinstance(value, list):
        return None
    found: dict[str, TodoItem] = {}
    for item in value:
        if not isinstance(item, dict):
            continue
        uid, summary = text(item.get("uid")), text(item.get("summary"))
        if uid is None or summary is None or uid in found:
            continue
        due = item.get("due")
        found[uid] = TodoItem(
            uid=uid,
            summary=summary,
            status=ha_enum(TodoItemStatus, item.get("status"))
            or TodoItemStatus.NEEDS_ACTION,
            due=parse_date(due) or parse_datetime(due),
            description=text(item.get("description"), MAX_DESCRIPTION_CHARS),
            completed=parse_datetime(item.get("completed")),
        )
    return list(found.values())


def link_due(due: date | datetime | None) -> str | None:
    """The due date or the due time in the form of the link."""
    if not isinstance(due, datetime):
        return None if due is None else due.isoformat()
    if due.tzinfo is None:
        due = due.replace(tzinfo=dt_util.get_default_time_zone())
    return due.astimezone(UTC).isoformat(timespec="seconds")


def link_fields(item: TodoItem) -> dict[str, str | None]:
    """The fields of an item that a person can change."""
    return {
        "summary": item.summary,
        "status": None if item.status is None else str(item.status),
        "due": link_due(item.due),
        "description": item.description or None,
    }


class HagentInputTodo(HagentInputEntity, TodoListEntity):
    """A to-do list. Each operation becomes an inbox item of the agent."""

    item_platform = "todo"

    @property
    def supported_features(self) -> TodoListEntityFeature:
        """The operations that the agent permits. The default is all."""
        names = self.option("features")
        found = TodoListEntityFeature(0)
        for name in FEATURES if names is None else texts(names):
            found |= FEATURES.get(name, TodoListEntityFeature(0))
        return found

    @property
    def todo_items(self) -> list[TodoItem] | None:
        """The items from the app."""
        return todo_items(self.input_value)

    async def async_create_todo_item(self, item: TodoItem) -> None:
        """Send a new item. The app makes its ``uid``."""
        fields = {k: v for k, v in link_fields(item).items() if v is not None}
        if fields.get("status") == TodoItemStatus.NEEDS_ACTION:
            del fields["status"]
        await self._send({"op": "create", "item": fields})

    async def async_update_todo_item(self, item: TodoItem) -> None:
        """Send the changed fields of an item. HA gives the full item."""
        old = next((i for i in self.todo_items or () if i.uid == item.uid), None)
        if old is None:
            msg = "hagent: the item is not in the list"
            raise ServiceValidationError(msg)
        before = link_fields(old)
        changes = {k: v for k, v in link_fields(item).items() if v != before[k]}
        if changes:
            await self._send({"op": "update", "uid": item.uid, "changes": changes})

    async def async_delete_todo_items(self, uids: list[str]) -> None:
        """Send one operation for all items."""
        await self._send({"op": "delete", "uids": list(dict.fromkeys(uids))})

    async def async_move_todo_item(
        self, uid: str, previous_uid: str | None = None
    ) -> None:
        """Send the new place of an item.

        HA gives no user for a move, and the entity can still have the context
        of an earlier action. The command must not name that person.
        """
        operation = {"op": "move", "uid": uid, "previous_uid": previous_uid}
        await self._send_as(operation, None)


class HagentOutputTodo(HagentOutputEntity, TodoListEntity):
    """A to-do list that HA only shows: it has no feature flag."""

    item_platform = "todo"
    _attr_supported_features = TodoListEntityFeature(0)

    @property
    def todo_items(self) -> list[TodoItem] | None:
        """The items from the app."""
        return todo_items(self.output_value)
