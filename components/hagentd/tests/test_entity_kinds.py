"""TASK-272: the kinds of managed inputs and outputs that TASK-272 adds, and the
rules that they share.

As in ``test_machine_inputs.py``, each test plays a machine agent over its
socket, with the real router, harness and inbox.
"""

from __future__ import annotations

from typing import Any

import pytest
from hagent_app.entities import pattern
from hagent_app.inputs import changes
from hagent_app.inputs.spec import (
    InputValueError,
    check_value,
    parse_spec,
)
from hagent_app.outputs import OutputsComponent
from hagent_app.tools.stores import StoreError
from pydantic import ValidationError
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from test_machine_inputs import _change, _put, _refused, _waiting

DATE = {"name": "Day", "platform": "date"}
TIME = {"name": "Wake", "platform": "time"}
MOMENT = {"name": "Next", "platform": "datetime"}


# ------------------------------------------------------- dates and times


@pytest.mark.parametrize(
    ("spec", "value", "stored", "bad"),
    [
        (
            DATE,
            "2026-02-28",
            "2026-02-28",
            [None, 20260228, "2026-02-30", "20260228", "2026-W09-6", "٢٠٢٦-02-28"],
        ),
        (
            TIME,
            "07:30:00",
            "07:30:00",
            [None, "07:30", "24:00:00", "7:30:00", "07:30:00.5", "07:30:00Z"],
        ),
        (
            MOMENT,
            "2026-01-31T08:30:00.75+01:00",
            "2026-01-31T07:30:00+00:00",
            [
                None,
                "2026-01-31T08:30:00",
                "2026-01-31 08:30:00Z",
                "2026-01-31T24:00:00Z",
                "0001-01-01T00:00:00+01:00",
                "9999-12-31T23:59:59-01:00",
                "2026-01-31T08:30:00+25:00",
            ],
        ),
    ],
    ids=["date", "time", "datetime"],
)
async def test_a_time_input_keeps_one_form(
    env: Env, spec: dict[str, Any], value: str, stored: str, bad: list[Any]
) -> None:
    parsed = parse_spec({**spec, "key": "x"})
    for wrong in bad:
        with pytest.raises(InputValueError):
            check_value(parsed, wrong)
        if wrong is not None:
            with pytest.raises(ValidationError):
                parse_spec({**spec, "key": "x", "initial": wrong})
    agent = await env.machine_agent()
    made = await _put(env, agent.id, "it", {**spec, "initial": value})
    assert (made["value"], made["value_at"]) == (stored, None)
    # The person gives the same value in another form: nothing changed.
    assert await _change(env, agent.id, "it", value) == {"status": "unchanged"}
    assert await _refused(env, agent.id, "it", bad[1]) == "invalid_value"


# ------------------------------------------------- options of old kinds

SENSOR = {"name": "S", "platform": "sensor"}
NUMBER = {"name": "N", "platform": "number", "min": 0, "max": 9}
TEXT = {"name": "T", "platform": "text"}


def _outputs(env: Env) -> OutputsComponent:
    outputs = env.machine.outputs
    assert outputs is not None
    return outputs


async def _output(env: Env, agent_id: str, key: str, **spec: Any) -> dict[str, Any]:
    status, body = await env.call(agent_id, "PUT", f"/outputs/{key}", spec)
    assert status in {200, 201}, body
    return dict(body)


async def _publish(
    env: Env, agent_id: str, key: str, **body: Any
) -> tuple[int, dict[str, Any]]:
    status, _ = await env.call(agent_id, "POST", f"/outputs/{key}/value", body)
    [row] = [o for o in await _outputs(env).link_outputs(agent_id) if o["key"] == key]
    return status, row


@pytest.mark.parametrize(
    "spec",
    [
        {**SENSOR, "entity_category": "config"},
        {**SENSOR, "enabled_default": "no"},
        {**SENSOR, "suggested_display_precision": 2},
        {**SENSOR, "unit": "W", "suggested_display_precision": 16},
        {**SENSOR, "unit": "W", "suggested_display_precision": True},
        {**SENSOR, "unit": "W", "device_class": "power", "suggested_unit": "kWh"},
        {**SENSOR, "unit": "°", "state_class": "measurement_angle", "options": ["a"]},
        {**SENSOR, "unit": "W", "state_class": "measurement_angle"},
        {**SENSOR, "device_class": "timestamp", "unit": "s"},
        {**SENSOR, "device_class": "uptime", "state_class": "measurement"},
        {"name": "B", "platform": "binary_sensor", "suggested_unit": "W"},
    ],
)
async def test_a_bad_output_option_is_refused(env: Env, spec: dict[str, Any]) -> None:
    agent = await env.machine_agent()
    status, body = await env.call(agent.id, "PUT", "/outputs/x", spec)
    assert (status, body["error"]["code"]) == (400, "bad_request")


# ---------------------------------------------------------- the pattern


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "(a+)+b",
        "a|b",
        "^a$",
        "a*?",
        "a++",
        "a{2}{3}",
        "a*b*c*",
        "a?b?c?",
        "a{0,1}b{0,1}c{0,1}",
        r"(a)\1",
        r"\1",
        r"\b",
        r"\Z",
        "(?i)a",
        "a{,5}",
        "[--]",
        "[a~~]",
        "[a&&b]",
        "[^a||b]",
        r"[\&&]",
        r"[\--]",
        "a{0}",
        "a{5,2}",
        "a{256}",
        "a{2",
        "a}",
        "[a",
        "[]",
        "[z-a]",
        "[[a]]",
        "[a--b]",
        "*a",
        "a\\",
        "a" * 101,
    ],
)
def test_a_pattern_that_can_block_is_refused(bad: str) -> None:
    with pytest.raises(ValueError, match="pattern"):
        pattern.check_pattern(bad)


# --------------------------------------------------------- the password


async def test_only_the_agent_sees_a_password(env: Env) -> None:
    agent = await env.machine_agent()
    word = "open-sesame-4711"
    await _put(env, agent.id, "pin", {**TEXT, "mode": "password"})
    [shown] = await env.inputs.overview(agent.id)
    assert (shown["value"], shown["value_set"]) == (None, False)
    await _change(env, agent.id, "pin", word)
    [shown] = await env.inputs.overview(agent.id)
    assert (shown["value"], shown["value_set"]) == (None, True)
    # HA and the agent get it.
    assert (await env.inputs.link_inputs(agent.id))[0]["value"] == word
    status, body = await env.call(agent.id, "GET", "/inbox?limit=10")
    assert status == 200
    [item] = [i for i in body["items"] if i["cause"] == "input"]
    assert item["data"]["data"]["value"] == word
    assert "value_set" not in item["data"]["data"]
    _, one = await env.call(agent.id, "GET", f"/inbox/{item['id']}")
    assert one["data"]["data"]["value"] == word
    # No other table holds it, so no page of the management API can show it.
    tables = await env.db("SELECT name FROM sqlite_master WHERE type = 'table'")
    for (name,) in tables:
        rows = await env.db(f'SELECT * FROM "{name}"')  # noqa: S608 - own names
        assert name == "managed_inputs" or word not in repr([tuple(r) for r in rows])
    # The input is no password now: the page would show the old one.
    made = await _put(env, agent.id, "pin", TEXT)
    assert made["value"] is None
    body = {**TEXT, "mode": "password", "initial": "x"}
    assert (await env.call(agent.id, "PUT", "/inputs/pin", body))[0] == 400


# ------------------------------------------------------ climate and fan

CLIMATE = {
    "name": "Heat",
    "platform": "climate",
    "hvac_modes": ["off", "heat", "auto"],
    "min_temp": 5,
    "max_temp": 25,
    "preset_modes": ["eco", "none"],
}
FAN = {
    "name": "Fan",
    "platform": "fan",
    "speed_count": 4,
    "preset_modes": ["sleep"],
    "oscillate": True,
    "direction": True,
}


async def _value(env: Env, agent_id: str, key: str) -> Any:
    [row] = [i for i in await env.inputs.link_inputs(agent_id) if i["key"] == key]
    return row["value"]


async def _set(env: Env, agent_id: str, key: str, value: Any) -> tuple[int, Any]:
    body = {"value": value}
    return await env.call(agent_id, "POST", f"/inputs/{key}/value", body)


async def test_a_patch_keeps_the_other_fields(env: Env) -> None:
    agent = await env.machine_agent()
    made = await _put(env, agent.id, "c", CLIMATE)
    assert made["value"] == {
        "hvac_mode": None,
        "target_temperature": None,
        "preset_mode": None,
        "current_temperature": None,
        "current_humidity": None,
        "hvac_action": None,
    }
    report = {"current_temperature": 18.5, "hvac_action": "idle", "hvac_mode": "heat"}
    assert (await _set(env, agent.id, "c", report))[0] == 200
    await _change(env, agent.id, "c", {"target_temperature": 21})
    # A report of the agent does not touch the target of the person.
    assert (await _set(env, agent.id, "c", {"current_temperature": 19}))[0] == 200
    await _change(env, agent.id, "c", {"preset_mode": "eco"})
    await _change(env, agent.id, "c", {"target_temperature": 21.5})
    same = {"target_temperature": 21.5, "preset_mode": "eco"}
    assert await _change(env, agent.id, "c", same) == {"status": "unchanged"}
    full = {
        "hvac_mode": "heat",
        "target_temperature": 21.5,
        "preset_mode": "eco",
        "current_temperature": 19,
        "current_humidity": None,
        "hvac_action": "idle",
    }
    assert await _value(env, agent.id, "c") == full
    [item] = await _waiting(env, agent.id, 3)
    assert item["data"]["data"]["value"] == full
    assert item["data"]["data"]["changes"] == same


def _fan(value: Any, *patches: dict[str, Any], spec: Any = FAN) -> dict[str, Any]:
    parsed = parse_spec({**spec, "key": "f"})
    memory: Any = {}
    for patch in patches:
        change = changes.apply(parsed, value, memory, patch, "ha")
        value, memory = change.value, change.memory
    return {k: v for k, v in value.items() if v is not None}


@pytest.mark.parametrize(
    ("patches", "value"),
    [
        ([{"on": True}], {"on": True}),
        ([{"percentage": 40}], {"on": True, "percentage": 40}),
        ([{"percentage": 0}], {"on": False, "percentage": 0}),
        ([{"preset_mode": "sleep"}], {"on": True, "preset_mode": "sleep"}),
        (
            [{"percentage": 40}, {"on": True, "preset_mode": "sleep"}],
            {"on": True, "preset_mode": "sleep"},
        ),
        (
            [{"preset_mode": "sleep"}, {"percentage": 60}],
            {"on": True, "percentage": 60},
        ),
        ([{"percentage": 40}, {"on": False}], {"on": False, "percentage": 0}),
        (
            [{"percentage": 40}, {"on": False}, {"on": True}],
            {"on": True, "percentage": 40},
        ),
        (
            [{"preset_mode": "sleep"}, {"percentage": 0}, {"on": True}],
            {"on": True, "preset_mode": "sleep"},
        ),
        ([{"percentage": 40}, {"on": True}], {"on": True, "percentage": 40}),
        (
            [{"on": False, "percentage": 0}, {"oscillating": True}],
            {"on": False, "percentage": 0, "oscillating": True},
        ),
        (
            [{"percentage": 40}, {"direction": "reverse"}],
            {"on": True, "percentage": 40, "direction": "reverse"},
        ),
    ],
)
def test_the_rules_of_a_fan(patches: list[Any], value: dict[str, Any]) -> None:
    assert _fan(None, *patches) == value


@pytest.mark.parametrize("ends", ["error", "refused"])
async def test_a_refused_change_puts_back_the_exact_value(env: Env, ends: str) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "f", FAN)
    await _change(env, agent.id, "f", {"percentage": 40})
    await _change(env, agent.id, "f", {"on": False})
    read = "SELECT * FROM managed_inputs WHERE agent_id = ?"
    [before] = await env.db(read, agent.id)
    submit = env.inputs.submit

    async def broken(request: Any) -> Any:
        [now] = await env.db(read, agent.id)
        assert tuple(now) != tuple(before)
        raise StoreError("queue_full", "no") if ends == "refused" else RuntimeError

    env.inputs.submit = broken
    with pytest.raises((StoreError, RuntimeError)):
        await _change(env, agent.id, "f", {"preset_mode": "sleep"})
    [after] = await env.db(read, agent.id)
    assert tuple(after) == tuple(before)
    env.inputs.submit = submit
    await _change(env, agent.id, "f", {"on": True})
    assert (await _value(env, agent.id, "f"))["percentage"] == 40


# ----------------------------------------------------------- to-do lists

TODO = {"name": "Chores", "platform": "todo"}


async def _items(env: Env, agent_id: str, key: str = "t") -> list[dict[str, Any]]:
    return list(await _value(env, agent_id, key))


async def _names(env: Env, agent_id: str) -> list[str]:
    return [i["summary"] for i in await _items(env, agent_id)]


async def _created(env: Env, agent_id: str, *names: str) -> list[str]:
    """The uids of new items that a person adds."""
    for name in names:
        operation = {"op": "create", "item": {"summary": name}}
        await _change(env, agent_id, "t", operation)
    return [i["uid"] for i in await _items(env, agent_id)]


async def test_each_to_do_change_reaches_the_agent(env: Env) -> None:
    agent = await env.machine_agent()
    made = await _put(env, agent.id, "t", TODO)
    assert (made["value"], len(made["features"])) == ([], 7)
    a, b, c = await _created(env, agent.id, "a", "b", "c")
    due = {"due": "2026-02-01T08:00:00+01:00", "description": "x\ny"}
    operations: list[dict[str, Any]] = [
        {"op": "update", "uid": a, "changes": {**due, "status": "completed"}},
        {"op": "move", "uid": c, "previous_uid": None},
        {"op": "move", "uid": c, "previous_uid": a},
        {"op": "delete", "uids": [a, b]},
    ]
    for operation in operations:
        await _change(env, agent.id, "t", operation)
    items = [i["data"]["data"] for i in await _waiting(env, agent.id, 7)]
    # Seven changes are seven items, in order, each with its person.
    assert [i["op"] for i in items] == [
        *["create"] * 3,
        "update",
        "move",
        "move",
        "delete",
    ]
    assert {i["user_name"] for i in items} == {"Ann"}
    assert all("value" not in i for i in items)
    changed = items[3]
    assert (changed["item"]["uid"], changed["item"]["summary"]) == (a, "a")
    assert changed["item"]["due"] == "2026-02-01T07:00:00+00:00"
    assert set(changed["changes"]) == {"due", "description", "status", "completed"}
    assert (items[5]["item"]["uid"], items[5]["previous_uid"]) == (c, a)
    assert [i["uid"] for i in items[6]["items"]] == [a, b]
    assert await _names(env, agent.id) == ["c"]


async def test_a_bad_operation_changes_nothing(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "t", TODO)
    [a] = await _created(env, agent.id, "a")
    before = await _items(env, agent.id)
    bad: list[Any] = [
        None,
        [],
        {"op": "replace", "items": []},
        {"op": "clear"},
        {"op": ["create"]},
        {"op": "create"},
        {"op": "create", "item": {}},
        {"op": "create", "item": {"summary": ""}},
        {"op": "create", "item": {"summary": "x" * 256}},
        {"op": "create", "item": {"summary": "\ud800"}},
        {"op": "create", "item": {"summary": "x", "uid": "mine"}},
        {"op": "create", "item": {"summary": "x", "due": "2026-02-01T08:00:00"}},
        {"op": "create", "item": {"summary": "x", "description": "x" * 1001}},
        {"op": "create", "item": {"summary": "x", "status": "done"}},
        {"op": "update", "uid": a, "changes": {}},
        {"op": "update", "uid": a, "changes": {"summary": None}},
        {"op": "update", "uid": a, "changes": {"completed": None}},
        {"op": "update", "uid": "none", "changes": {"summary": "b"}},
        {"op": "delete", "uids": []},
        {"op": "delete", "uids": [a, "none"]},
        {"op": "delete", "uids": [[a]]},
        {"op": "move", "uid": a, "previous_uid": a},
        {"op": "move", "uid": a, "previous_uid": "none"},
        {"op": "delete", "uids": [a], "more": 1},
    ]
    for operation in bad:
        code = await _refused(env, agent.id, "t", operation)
        assert code == "invalid_value", operation
    assert await _items(env, agent.id) == before


async def test_a_full_write_never_removes_a_new_item(env: Env) -> None:
    agent = await env.machine_agent()
    url = "/inputs/t/value"
    await _put(env, agent.id, "t", TODO)
    assert (await _set(env, agent.id, "t", [{"summary": "a"}]))[0] == 400
    body: dict[str, Any] = {"value": [{"summary": "a"}], "expected_value_at": None}
    status, first = await env.call(agent.id, "POST", url, body)
    assert status == 200
    # A person adds an item after the read of the agent.
    await _created(env, agent.id, "of the person")
    body = {"value": first["value"], "expected_value_at": first["value_at"]}
    status, answer = await env.call(agent.id, "POST", url, body)
    assert (status, answer["error"]["code"]) == (409, "conflict")
    assert await _names(env, agent.id) == ["a", "of the person"]
    # With a new read the write is good. A known uid keeps its item.
    _, read = await env.call(agent.id, "GET", "/inputs")
    row = read["inputs"][0]
    a, person = row["value"]
    body = {
        "value": [person, {"summary": "new"}, {**a, "status": "completed"}],
        "expected_value_at": row["value_at"],
    }
    status, answer = await env.call(agent.id, "POST", url, body)
    assert (status, [i["summary"] for i in answer["value"]]) == (
        200,
        ["of the person", "new", "a"],
    )
    assert answer["value"][0] == person
    assert answer["value"][2]["completed"] is not None
    body["expected_value_at"] = answer["value_at"]
    wrong: list[Any] = [[person] * 2, [{**person, "uid": "x"}], ["a"], None, [{}]]
    for bad in wrong:
        status, _ = await env.call(agent.id, "POST", url, {**body, "value": bad})
        assert status == 400, bad


# ---------------------------------------------- read-only fan and to-do


# ------------------------------------------------ events and trackers

BELL = {"name": "Bell", "platform": "event", "event_types": ["ring"]}


@pytest.mark.parametrize(
    ("code", "status", "found"),
    [
        (None, 200, None),
        ("ha_unavailable", 503, "ha_unavailable"),
        ("not_ready", 503, "not_ready"),
        ("delivery_unknown", 504, "delivery_unknown"),
        ("entity_disabled", 409, "entity_disabled"),
        ("unknown_output", 404, "not_found"),
        ("invalid_event", 400, "bad_request"),
    ],
)
async def test_the_route_of_an_event(
    env: Env, code: str | None, status: int, found: str | None
) -> None:
    agent = await env.machine_agent()
    await _output(env, agent.id, "bell", **BELL)
    sent: list[dict[str, Any]] = []

    async def send(_agent_id: str, event: dict[str, Any], _prepare: Any) -> None:
        sent.append(event)
        if code is not None:
            raise StoreError(code, "no")

    _outputs(env).send_event = send
    for _ in range(2):
        got, answer = await env.call(
            agent.id, "POST", "/outputs/bell/value", {"value": "ring"}
        )
        assert got == status
        assert (answer["changed"] if found is None else answer["error"]["code"]) == (
            found or True
        )
    assert len(sent) == 2
    # The bulk route fires nothing.
    body = {"values": {"bell": "ring"}}
    assert (await env.call(agent.id, "POST", "/outputs/values", body))[0] == 400
    assert (await _publish(env, agent.id, "bell", available=False))[0] == 200
    assert len(sent) == 2


async def test_a_device_tracker(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG")
    agent = await env.machine_agent()
    tracker = {"name": "Van", "platform": "device_tracker"}
    row = await _output(env, agent.id, "van", **tracker)
    assert row["source_type"] == "gps"
    position = {"latitude": 12.345678, "longitude": -98.765432}
    status, row = await _publish(env, agent.id, "van", value=position)
    assert (status, row["value"]) == (200, {**position, "accuracy": 0})
    good: list[Any] = [{"in_zones": ["zone.home"]}, {"in_zones": []}, None]
    for value in good:
        status, row = await _publish(env, agent.id, "van", value=value)
        assert (status, row["value"]) == (200, value)
    bad: list[Any] = [
        {},
        {"latitude": 1},
        {"latitude": 91, "longitude": 0},
        {"latitude": 1, "longitude": 181},
        {"latitude": 1, "longitude": 1, "accuracy": -1},
        {"latitude": 1, "longitude": True},
        {**position, "in_zones": []},
        {"in_zones": ["home"]},
        {"in_zones": ["zone.a", "zone.a"]},
        {"in_zones": [1]},
        {"in_zones": [f"zone.z{n}" for n in range(21)]},
        "home",
    ]
    for value in bad:
        assert (await _publish(env, agent.id, "van", value=value))[0] == 400, value
    attributes = {"latitude": 1}
    status, _ = await _publish(env, agent.id, "van", value=None, attributes=attributes)
    assert status == 400
    # The position is in no log and in no history.
    await _publish(env, agent.id, "van", value=position)
    history = await env.db("SELECT value FROM output_writes")
    assert {r[0] for r in history} == {None}
    assert "12.345678" not in caplog.text
    [item] = await _outputs(env).overview(agent.id)
    assert (item["last"]["value"], item["value"]) == (
        None,
        {**position, "accuracy": 0},
    )
    status, _ = await env.call(
        agent.id, "PUT", "/outputs/van", {**tracker, "source_type": "wifi"}
    )
    assert status == 400


# ------------------------------------------------------- half characters


@pytest.mark.parametrize("half", ["a\ud800b", "\udfff", "\ud83d"])
async def test_a_text_with_half_a_character_is_refused(env: Env, half: str) -> None:
    """Each text of the agent and of HA. Never an HTTP 500."""
    agent = await env.machine_agent()

    async def no(method: str, path: str, body: Any) -> None:
        status, answer = await env.call(agent.id, method, path, body)
        assert (status, answer["error"]["code"]) == (400, "bad_request"), body

    await _output(env, agent.id, "s", **SENSOR)
    await _output(env, agent.id, "d", **SENSOR, device_class="date")
    await _output(env, agent.id, "l", **TODO)
    await _output(env, agent.id, "f", **FAN)
    for key, value in {
        "s": half,
        "d": half,
        "l": [{"summary": half}],
        "f": {"preset_mode": half},
    }.items():
        await no("POST", f"/outputs/{key}/value", {"value": value})
        await no("POST", "/outputs/values", {"values": {key: value}})
    for attributes in ({"a": half}, {"a": [{"b": half}]}, {"a": {half: 1}}, {half: 1}):
        await no("POST", "/outputs/s/value", {"value": "x", "attributes": attributes})
    for more in ({"name": half}, {"unit": half}, {"attribution": half}, {half: 1}):
        await no("PUT", "/outputs/s", {**SENSOR, **more})
    enum = {**SENSOR, "device_class": "enum", "options": [half]}
    await no("PUT", "/outputs/e", enum)
    device = {"name": "D", "manufacturer": half}
    await no("PUT", "/outputs/devices/d", device)
    specs: dict[str, tuple[dict[str, Any], Any]] = {
        "text": (TEXT, half),
        "select": ({"name": "S", "platform": "select", "options": ["a"]}, half),
        "date": (DATE, half),
        "datetime": (MOMENT, half),
        "climate": (CLIMATE, {"preset_mode": half}),
        "fan": (FAN, {half: 1}),
        "todo": (TODO, {"op": "create", "item": {"summary": half}}),
        "number": (NUMBER, half),
    }
    for key, (spec, value) in specs.items():
        await no("PUT", f"/inputs/{key}", {**spec, "name": half})
        await _put(env, agent.id, key, spec)
        assert await _refused(env, agent.id, key, value) == "invalid_value", key
        await no("POST", f"/inputs/{key}/value", {"value": value})
    await no("PUT", "/inputs/text", {**TEXT, "pattern": half})
    for item in ({"summary": half}, {"summary": "a", "description": half}, {half: 1}):
        await no("POST", "/inputs/todo/items", item)
    uid = {"op": "delete", "uids": [half]}
    assert await _refused(env, agent.id, "todo", uid) == "invalid_value"


# --------------------------------------------------- an older integration


# ------------------------------------------------------ existing agents


# -------------------------------------------------------- the option table

ANY = {
    "name": "It",
    "icon": "mdi:cog",
    "device": "box",
    "enabled_default": False,
    "visible_default": False,
    "attribution": "Data of a test",
}
ANY_INPUT = {
    **ANY,
    "inbox": "people",
    "assumed_state": True,
    "entity_category": "config",
}
ANY_OUTPUT = {**ANY, "entity_category": "diagnostic"}
ALL_FAN = {
    "speed_count": 4,
    "preset_modes": ["eco"],
    "oscillate": True,
    "direction": True,
}
ALL_CLIMATE = {
    "hvac_modes": ["off", "heat_cool"],
    "unit": "°F",
    "target": "both",
    "min_temp": 41,
    "max_temp": 86,
    "target_temp_step": 0.5,
    "precision": 0.1,
    "target_humidity": True,
    "min_humidity": 20,
    "max_humidity": 80,
    "target_humidity_step": 5,
    "preset_modes": ["eco"],
    "fan_modes": ["low"],
    "swing_modes": ["on"],
    "swing_horizontal_modes": ["wide"],
}
ENERGY = {"unit": "Wh", "device_class": "energy", "state_class": "total"}
# Together, the specs of one kind have each of its options.
FULL_INPUTS: list[dict[str, Any]] = [
    {"platform": "button", "device_class": "restart"},
    {"platform": "select", "options": ["a", "b"], "initial": "b"},
    {
        "platform": "number",
        "min": 1,
        "max": 9,
        "step": 0.5,
        "unit": "°C",
        "mode": "box",
        "device_class": "temperature",
        "initial": 2,
    },
    {
        "platform": "text",
        "min": 2,
        "max": 4,
        "mode": "text",
        "pattern": "[a-z]+",
        "initial": "abc",
    },
    {"platform": "text", "mode": "password"},
    {"platform": "switch", "device_class": "outlet", "initial": True},
    {"platform": "date", "initial": "2026-02-01"},
    {"platform": "time", "initial": "07:30:00"},
    {"platform": "datetime", "initial": "2026-02-01T07:30:00+00:00"},
    {"platform": "climate", **ALL_CLIMATE},
    {"platform": "fan", **ALL_FAN},
    {
        "platform": "light",
        "color_modes": ["color_temp", "rgbww", "white"],
        "min_color_temp_kelvin": 2200,
        "max_color_temp_kelvin": 6000,
        "effects": ["off", "candle"],
        "transition": True,
        "flash": True,
    },
    {"platform": "todo", "features": ["create", "move"]},
]
FULL_OUTPUTS: list[dict[str, Any]] = [
    {
        "platform": "sensor",
        **ENERGY,
        "suggested_display_precision": 1,
        "suggested_unit": "kWh",
    },
    {"platform": "sensor", "options": ["a", "b"], "device_class": "enum"},
    {"platform": "binary_sensor", "device_class": "door"},
    {"platform": "fan", **ALL_FAN},
    {"platform": "todo"},
    {"platform": "event", "event_types": ["ring"], "device_class": "doorbell"},
    {"platform": "image"},
    {"platform": "device_tracker", "source_type": "bluetooth_le"},
]
FULL_DEVICE = {
    "name": "Box",
    "suggested_area": "Attic",
    "model": "M",
    "manufacturer": "Maker",
    "model_id": "M-1",
    "sw_version": "1.2",
    "hw_version": "B",
    "serial_number": "42",
    "configuration_url": "https://example.com/box",
}


@pytest.mark.parametrize(
    ("group", "spec"),
    [
        *(("inputs", {**ANY_INPUT, **s}) for s in FULL_INPUTS),
        *(("outputs", {**ANY_OUTPUT, **s}) for s in FULL_OUTPUTS),
    ],
    ids=lambda v: v if isinstance(v, str) else v["platform"],
)
async def test_each_option_reaches_the_agent_and_the_link(
    env: Env, group: str, spec: dict[str, Any]
) -> None:
    agent = await env.machine_agent()
    status, _ = await env.call(agent.id, "PUT", "/outputs/devices/box", FULL_DEVICE)
    assert status == 201
    status, row = await env.call(agent.id, "PUT", f"/{group}/it", spec)
    assert (status, {k: row.get(k) for k in spec}) == (201, spec)
    _, listed = await env.call(agent.id, "GET", f"/{group}")
    [row] = listed[group]
    assert {k: row.get(k) for k in spec} == spec
    assert env.machine.outputs is not None
    if group == "inputs":
        [sent] = await env.inputs.link_inputs(agent.id)
    else:
        [sent] = await env.machine.outputs.link_outputs(agent.id)
    # The first value and the inbox are for the app only.
    want = {k: v for k, v in spec.items() if k not in {"initial", "inbox"}}
    assert {k: sent.get(k) for k in want} == want
    [device] = await env.machine.outputs.link_devices(agent.id)
    assert {k: device.get(k) for k in FULL_DEVICE} == FULL_DEVICE


async def test_a_password_has_no_first_value(env: Env) -> None:
    """The spec is not secret: the management API shows it."""
    agent = await env.machine_agent()
    spec = {"name": "Code", "platform": "text", "initial": "first-secret"}
    body = {**spec, "mode": "password"}
    assert (await env.call(agent.id, "PUT", "/inputs/code", body))[0] == 400
    # A text with a first value cannot become a password with it either.
    assert (await env.call(agent.id, "PUT", "/inputs/code", spec))[0] == 201
    assert (await env.call(agent.id, "PUT", "/inputs/code", body))[0] == 400
