"""The to-do list input and the read-only to-do list output (TASK-272).

These tests also run on HA Core 2026.11 (``tests/world.py``)."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.const import STATE_UNKNOWN
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .world import GARBAGE, Json, World, item, problems, survives_garbage

MILK = {
    "uid": "u1",
    "summary": "Milk",
    "status": "needs_action",
    "due": "2026-03-04",
    "description": "Two bottles",
    "completed": None,
}
BREAD = {
    "uid": "u2",
    "summary": "Bread",
    "status": "completed",
    "due": "2026-03-04T08:00:00+00:00",
    "description": None,
    "completed": "2026-03-01T08:00:00+00:00",
}
EGGS = MILK | {"uid": "u3", "summary": "Eggs", "due": None, "description": None}
FEATURES = [
    "create",
    "update",
    "delete",
    "move",
    "due_date",
    "due_datetime",
    "description",
]
LIST = item("shop", "todo", features=FEATURES, value=[MILK, BREAD, EGGS])
SHOWN = item("shop", "todo", value=[MILK, BREAD, EGGS])


async def items_of(world: World, kind: str = "input") -> list[Json]:
    entity_id = world.state(kind, "todo", "shop").entity_id
    found: Any = await world.hass.services.async_call(
        "todo",
        "get_items",
        {"entity_id": entity_id},
        blocking=True,
        return_response=True,
    )
    items: list[Json] = found[entity_id]["items"]
    return items


@pytest.mark.parametrize(
    ("kind", "good"), [("input", LIST), ("output", SHOWN)], ids=["input", "output"]
)
async def test_a_bad_list_stops_no_entity(
    world: World, caplog: pytest.LogCaptureFixture, kind: str, good: Json
) -> None:
    await survives_garbage(world, caplog, kind, good)


async def test_a_bad_item_does_not_hide_the_other_items(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    bad = [MILK | {name: value} for name in MILK for value in GARBAGE]
    await world.push(inputs=[LIST | {"value": [BREAD, *bad, *GARBAGE, EGGS]}])
    found = {each["uid"]: each["summary"] for each in await items_of(world)}
    assert (found["u2"], found["u3"]) == ("Bread", "Eggs")
    assert problems(caplog) == []


async def test_a_list_shows_its_items(world: World) -> None:
    await world.push(inputs=[LIST])
    state = world.state("input", "todo", "shop")
    # HA counts the open items.
    assert state.state == "2"
    assert state.attributes["supported_features"] == 127
    milk, bread, eggs = await items_of(world)
    assert milk == {k: v for k, v in MILK.items() if v is not None}
    assert bread["status"] == "completed"
    assert dt_util.parse_datetime(bread["due"]) == dt_util.parse_datetime(
        "2026-03-04T08:00:00+00:00"
    )
    assert "due" not in eggs
    await world.push(inputs=[LIST | {"value": None, "features": ["create"]}])
    state = world.state("input", "todo", "shop")
    assert state.state == STATE_UNKNOWN
    assert state.attributes["supported_features"] == 1
    # A new input starts with an empty list and no value time.
    await world.push(inputs=[LIST | {"value": [], "value_at": None}])
    assert world.state("input", "todo", "shop").state == "0"


@pytest.mark.parametrize(
    ("service", "data", "operation"),
    [
        (
            "add_item",
            {"item": "Tea"},
            {"op": "create", "item": {"summary": "Tea"}},
        ),
        (
            "add_item",
            {"item": "Tea", "due_date": "2026-04-05", "description": "Green"},
            {
                "op": "create",
                "item": {
                    "summary": "Tea",
                    "due": "2026-04-05",
                    "description": "Green",
                },
            },
        ),
        (
            "add_item",
            {"item": "Tea", "due_datetime": "2026-04-05T10:00:00+02:00"},
            {
                "op": "create",
                "item": {"summary": "Tea", "due": "2026-04-05T08:00:00+00:00"},
            },
        ),
        # Only the changed field: the agent can change another one.
        (
            "update_item",
            {"item": "u1", "status": "completed"},
            {"op": "update", "uid": "u1", "changes": {"status": "completed"}},
        ),
        (
            "update_item",
            {"item": "Milk", "rename": "Oat milk", "description": "Two bottles"},
            {"op": "update", "uid": "u1", "changes": {"summary": "Oat milk"}},
        ),
        (
            "update_item",
            {"item": "u1", "due_date": None, "description": None},
            {
                "op": "update",
                "uid": "u1",
                "changes": {"due": None, "description": None},
            },
        ),
        (
            "remove_item",
            {"item": ["Milk", "u3"]},
            {"op": "delete", "uids": ["u1", "u3"]},
        ),
        ("remove_completed_items", {}, {"op": "delete", "uids": ["u2"]}),
    ],
)
async def test_each_todo_action_sends_one_operation(
    world: World, service: str, data: Json, operation: Json
) -> None:
    await world.push(inputs=[LIST])
    assert await world.sent("todo", service, "shop", data) == operation


async def test_an_update_that_changes_nothing_sends_nothing(world: World) -> None:
    await world.push(inputs=[LIST])
    data = {"item": "u2", "due_datetime": "2026-03-04T09:00:00+01:00"}
    assert await world.call("todo", "update_item", "shop", data) == []


async def test_a_move_names_no_person(world: World) -> None:
    await world.push(inputs=[LIST])
    # The entity keeps the context of this action for some seconds.
    await world.sent("todo", "add_item", "shop", {"item": "Tea"})
    entity: Any = world.hass.data["entity_components"]["todo"].get_entity(
        world.entity_id("input", "todo", "shop")
    )
    await entity.async_move_todo_item("u3", "u1")
    await entity.async_move_todo_item("u3")
    first, second = world.commands[-2:]
    assert first["value"] == {"op": "move", "uid": "u3", "previous_uid": "u1"}
    assert second["value"] == {"op": "move", "uid": "u3", "previous_uid": None}
    for command in (first, second):
        assert (command["user_id"], command["user_name"]) == (None, None)
        assert command["context_id"] is None


async def test_a_refused_operation_shows_the_error(world: World) -> None:
    await world.push(inputs=[LIST])
    world.error = ("invalid_value", "the list is full")
    with pytest.raises(HomeAssistantError, match="the list is full"):
        await world.call("todo", "add_item", "shop", {"item": "Tea"})
    assert world.state("input", "todo", "shop").state == "2"


async def test_a_read_only_list(world: World) -> None:
    """The output has the key and the platform of the input."""
    await world.push(inputs=[LIST | {"value": []}], outputs=[SHOWN])
    assert world.state("input", "todo", "shop").state == "0"
    state = world.state("output", "todo", "shop")
    assert state.state == "2"
    assert state.attributes["supported_features"] == 0
    assert len(await items_of(world, "output")) == 3
    with pytest.raises(HomeAssistantError):
        await world.hass.services.async_call(
            "todo",
            "add_item",
            {"entity_id": state.entity_id, "item": "Tea"},
            blocking=True,
        )
    assert world.commands == []
    await world.push(outputs=[SHOWN])
    assert world.entity_id("input", "todo", "shop") is None
    assert world.state("output", "todo", "shop").state == "2"
