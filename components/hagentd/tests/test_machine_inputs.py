"""TASK-271: the managed inputs of a machine agent (design-machine section
5.3.1).

Each test plays a machine agent over its UNIX socket, with the real router,
harness and inbox. ``InputsComponent.change`` is the call of the integration
link; ``test_link.py`` tests the link itself.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents.store import delete_agent
from hagent_app.http import HttpServer
from hagent_app.inputs.component import InputsComponent
from hagent_app.inputs.spec import InputValueError, check_value, parse_spec
from hagent_app.link.protocol import LinkError, parse_input
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine.metadata import _INPUT_FIELDS
from hagent_app.router.errors import RouterNotRunningError
from hagent_app.router.models import MAX_WAITING_INPUTS, InvocationRequest
from hagent_app.tools.stores import StoreError
from pydantic import ValidationError
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture

BUTTON = {"name": "Too cold", "platform": "button", "icon": "mdi:snowflake"}
MODE = {"name": "Mode", "platform": "select", "options": ["eco", "boost"]}
TARGET = {"name": "Target", "platform": "number", "min": 5, "max": 25, "step": 0.5}
NOTE = {"name": "Note", "platform": "text", "max": 40}
AWAY = {"name": "Away", "platform": "switch"}
# Each kind with a value that HA sends.
KINDS: list[tuple[dict[str, Any], Any]] = [
    (BUTTON, None),
    (MODE, "boost"),
    (TARGET, 21.5),
    (NOTE, "The window is open"),
    (AWAY, True),
]
# With no HA in the test, the app cannot know the names.
NONE = {"inputs": [], "names_can_be_old": True}
IDS = [str(spec["platform"]) for spec, _ in KINDS]


async def _put(env: Env, agent_id: str, key: str, spec: dict[str, Any]) -> Any:
    status, body = await env.call(agent_id, "PUT", f"/inputs/{key}", spec)
    assert status in (200, 201), body
    return body


async def _change(  # noqa: PLR0913 - one value for each field of the command
    env: Env,
    agent_id: str,
    key: str,
    value: Any,
    user: str | None = "ann",
    *,
    unit: tuple[str | None] | None = None,
) -> dict[str, Any]:
    return await env.inputs.change(
        agent_id,
        key,
        value,
        user_id=user,
        user_name=None if user is None else user.title(),
        context_id="ctx",
        **({} if unit is None else {"unit": unit}),
    )


async def _refused(env: Env, agent_id: str, key: str, value: Any) -> str:
    with pytest.raises(StoreError) as err:
        await _change(env, agent_id, key, value)
    return err.value.code


async def _put_in(env: Env, agent_id: str, count: int) -> None:
    """Wait until ``count`` changes are in the inbox."""
    async with asyncio.timeout(20):
        while True:
            rows = await env.db(
                "SELECT COALESCE(SUM(json_extract(data, '$.count')), 0)"
                " FROM machine_inbox WHERE agent_id = ?",
                agent_id,
            )
            if rows[0][0] >= count:
                break
            await asyncio.sleep(0.01)
    assert rows[0][0] == count


async def _waiting(env: Env, agent_id: str, count: int) -> list[dict[str, Any]]:
    """The items that wait, when ``count`` changes are in the inbox."""
    await _put_in(env, agent_id, count)
    return await env.read(agent_id, limit=100)


# ------------------------------------------------------------- the spec


@pytest.mark.parametrize(
    "bad",
    [
        {**TARGET, "min": 30},
        {**TARGET, "initial": 99},
        {**TARGET, "max": 1e300},
        {**TARGET, "colour": "red"},
        {**MODE, "options": []},
        {**MODE, "options": ["a", "a"]},
        {**MODE, "initial": "off"},
        {**NOTE, "min": 50},
        {**NOTE, "max": 256},
        {**NOTE, "initial": "a\nb"},
        {**NOTE, "pattern": "(a+)+"},
        {**BUTTON, "inbox": "Not a name"},
        {**BUTTON, "device": "Not a key"},
        {**BUTTON, "initial": True},
        {"name": "Room", "platform": "sensor"},
    ],
)
def test_a_bad_spec_fails(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        parse_spec({**bad, "key": "x"})


@pytest.mark.parametrize(
    ("spec", "bad"),
    [
        (BUTTON, [True, "x", 0]),
        (MODE, [None, "off", 1]),
        (TARGET, [None, True, "20", 4.9, 26, float("nan"), float("inf"), 10**400]),
        (NOTE, [None, 3, "x" * 41]),
        (AWAY, [None, 1, "on"]),
    ],
    ids=IDS,
)
def test_a_value_outside_the_spec_fails(spec: dict[str, Any], bad: list[Any]) -> None:
    parsed = parse_spec({**spec, "key": "x"})
    for value in bad:
        with pytest.raises(InputValueError):
            check_value(parsed, value)


# ------------------------------------------------------------ the routes


@pytest.mark.parametrize(("spec", "value"), KINDS, ids=IDS)
async def test_an_agent_makes_changes_and_removes_an_input(
    env: Env, spec: dict[str, Any], value: Any
) -> None:
    agent = await env.machine_agent()
    seen: list[Any] = []
    env.h.agents._events.subscribe(seen.append)
    status, made = await env.call(agent.id, "PUT", "/inputs/it", spec)
    assert (status, made["name"], made["inbox"]) == (201, spec["name"], "default")
    assert made["unique_id"] == f"{agent.id}_input_it"
    # The same body again, as at each start of an agent: no change, no event.
    seen.clear()
    assert await env.call(agent.id, "PUT", "/inputs/it", spec) == (200, made)
    assert [e for e in seen if e.topic == "inputs"] == []
    changed = await _put(env, agent.id, "it", {**spec, "name": "New"})
    assert (changed["name"], changed["unique_id"]) == ("New", made["unique_id"])
    if spec is not BUTTON:
        status, got = await env.call(
            agent.id, "POST", "/inputs/it/value", {"value": value}
        )
        assert (status, got["changed"], got["value"]) == (200, True, value)
        # A new spec that permits the value keeps it.
        assert (await _put(env, agent.id, "it", spec))["value"] == value
    _, listed = await env.call(agent.id, "GET", "/inputs")
    assert [i["key"] for i in listed["inputs"]] == ["it"]
    assert (await env.call(agent.id, "DELETE", "/inputs/it"))[0] == 204
    assert (await env.call(agent.id, "DELETE", "/inputs/it"))[0] == 404
    assert await env.call(agent.id, "GET", "/inputs") == (200, NONE)


async def test_the_app_refuses_a_bad_put_or_value(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "target", TARGET)
    await _put(env, agent.id, "cold", BUTTON)
    cases: list[tuple[str, str, Any]] = [
        ("PUT", "/inputs/target", AWAY),  # the platform is fixed
        ("PUT", "/inputs/target", {**TARGET, "key": "other"}),
        ("PUT", "/inputs/target", {**TARGET, "device": "boiler"}),
        ("PUT", "/inputs/Bad", TARGET),
        ("PUT", "/inputs/new", []),
        ("PUT", "/inputs/new", {"platform": "switch"}),
        ("POST", "/inputs/target/value", {"value": 99}),
        ("POST", "/inputs/target/value", {"value": 20, "more": 1}),
        ("POST", "/inputs/cold/value", {"value": None}),
    ]
    for method, path, body in cases:
        status, found = await env.call(agent.id, method, path, body)
        assert (status, found["error"]["code"]) == (400, "bad_request"), path
    status, _ = await env.call(agent.id, "POST", "/inputs/none/value", {"value": 1})
    assert status == 404
    assert [r.key for r in await env.inputs.rows(agent.id)] == ["cold", "target"]


async def test_an_agent_cannot_reach_an_input_of_another_agent(env: Env) -> None:
    owner, other = await env.machine_agent(), await env.machine_agent()
    await _put(env, owner.id, "away", AWAY)
    assert await env.call(other.id, "GET", "/inputs") == (200, NONE)
    for method, path, body in [
        ("POST", "/inputs/away/value", {"value": True}),
        ("DELETE", "/inputs/away", None),
    ]:
        status, found = await env.call(other.id, method, path, body)
        assert (status, found["error"]["code"]) == (404, "not_found")
    # A PUT makes an input of the caller. The input of the owner stays.
    await _put(env, other.id, "away", {**AWAY, "name": "Mine"})
    [row] = await env.inputs.rows(owner.id)
    assert (row.spec["name"], row.value) == ("Away", None)
    # The owner alone gets the item.
    await _change(env, owner.id, "away", True)
    assert len(await _waiting(env, owner.id, 1)) == 1
    assert await env.read(other.id) == []


async def test_a_spec_change_drops_a_value_that_it_refuses(env: Env) -> None:
    agent = await env.machine_agent()
    # Nobody set a value: the input follows ``initial``.
    assert (await _put(env, agent.id, "target", {**TARGET, "initial": 18}))[
        "value"
    ] == 18
    assert (await _put(env, agent.id, "target", {**TARGET, "initial": 19}))[
        "value"
    ] == 19
    await env.call(agent.id, "POST", "/inputs/target/value", {"value": 24})
    body = await _put(env, agent.id, "target", {**TARGET, "max": 22, "initial": 19})
    assert (body["value"], body["value_at"]) == (19, None)


async def test_a_device_with_an_input_cannot_go(env: Env) -> None:
    agent = await env.machine_agent()
    await env.call(agent.id, "PUT", "/outputs/devices/bed", {"name": "Bed"})
    made = await _put(env, agent.id, "target", {**TARGET, "device": "bed"})
    assert made["device"] == "bed"
    status, body = await env.call(agent.id, "DELETE", "/outputs/devices/bed")
    assert (status, body["error"]["code"]) == (409, "device_in_use")
    assert "the inputs target" in body["error"]["message"]
    await _put(env, agent.id, "target", TARGET)
    assert (await env.call(agent.id, "DELETE", "/outputs/devices/bed"))[0] == 204


async def test_the_guardrails_count_the_outputs_and_the_inputs(env: Env) -> None:
    agent = await env.machine_agent(
        guardrails={"max_outputs": 2, "output_platforms": ["sensor", "switch"]}
    )
    sensor = {"name": "Heat", "platform": "sensor"}
    assert (await env.call(agent.id, "PUT", "/outputs/a", sensor))[0] == 201
    status, body = await env.call(agent.id, "PUT", "/inputs/cold", BUTTON)
    assert (status, "output_platforms" in body["error"]["message"]) == (400, True)
    await _put(env, agent.id, "away", AWAY)
    for path, spec in (("/inputs/more", AWAY), ("/outputs/b", sensor)):
        status, body = await env.call(agent.id, "PUT", path, spec)
        assert (status, "at most 2" in body["error"]["message"]) == (400, True)
    # A change of an input that exists still works at the limit.
    await _put(env, agent.id, "away", {**AWAY, "name": "Out"})


async def test_the_specs_have_a_link_bound(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "away", AWAY)
    monkeypatch.setattr("hagent_app.link.protocol.MAX_OUTPUTS_BYTES", 3000)
    status, body = await env.call(agent.id, "PUT", "/inputs/more", AWAY)
    assert (status, body["error"]["code"]) == (413, "outputs_too_large")
    assert [r.key for r in await env.inputs.rows(agent.id)] == ["away"]


# ------------------------------------------------------- a change from HA


@pytest.mark.parametrize(("spec", "value"), KINDS, ids=IDS)
async def test_a_change_makes_one_item_in_the_inbox_of_the_input(
    env: Env, spec: dict[str, Any], value: Any
) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "it", {**spec, "inbox": "people"})
    reply = await _change(env, agent.id, "it", value)
    assert reply["status"] == "queued"
    [item] = await env.read(agent.id, inbox="people", wait=25)
    assert await env.read(agent.id) == []
    assert (item["kind"], item["cause"]) == ("trigger", "input")
    assert item["invocation_id"] == reply["invocation_id"]
    # The divider has the name that the agent gave, never the value.
    assert item["cause_text"] == f"Input change '{spec['name']}'"
    assert item["data"]["trigger"] == {"input": "it"}
    data = dict(item["data"]["data"])
    # The agent reads the value that the item has.
    [row] = await env.inputs.rows(agent.id)
    assert (row.value, row.value_at) == (value, data.pop("changed_at"))
    assert data == {
        "key": "it",
        "name": spec["name"],
        "platform": spec["platform"],
        "value": value,
        "user_id": "ann",
        "user_name": "Ann",
    }
    assert item["data"]["count"] == 1


async def test_an_automation_gives_an_item_with_no_person(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "away", AWAY)
    await _change(env, agent.id, "away", True, user=None)
    [item] = await _waiting(env, agent.id, 1)
    data = item["data"]["data"]
    assert (data["user_id"], data["user_name"]) == (None, None)


async def test_the_own_value_of_the_agent_makes_no_item(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "target", TARGET)
    await _change(env, agent.id, "target", 20)
    [item] = await _waiting(env, agent.id, 1)
    status, body = await env.call(
        agent.id, "POST", "/inputs/target/value", {"value": 22}
    )
    assert (status, body["changed"]) == (200, True)
    [row] = await env.inputs.rows(agent.id)
    assert (row.value, row.user_id, row.context_id) == (22, None, body["context_id"])
    status, body = await env.call(
        agent.id, "POST", "/inputs/target/value", {"value": 22}
    )
    assert (status, body["changed"]) == (200, False)
    # A restart of the app: a new component reads the same input and value.
    restarted = InputsComponent()
    restarted.bind(env.inputs._db())
    assert await restarted.link_inputs(agent.id) == [row.link()]
    # The same value from HA is no change too.
    assert await _change(env, agent.id, "target", 22) == {"status": "unchanged"}
    rows = await env.db("SELECT COUNT(*) FROM machine_inbox")
    assert rows[0][0] == 1
    await env.ack(agent.id, item["id"])


async def test_a_fast_slider_is_one_item_with_the_newest_value(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "target", TARGET)
    await _put(env, agent.id, "away", AWAY)
    values = [5 + i * 0.5 for i in range(40)]
    await asyncio.gather(*(_change(env, agent.id, "target", v) for v in values))
    await _change(env, agent.id, "away", True)
    items = await _waiting(env, agent.id, 41)
    assert len(items) == 2
    slider = next(i for i in items if i["data"]["trigger"] == {"input": "target"})
    assert slider["data"]["count"] == 40
    [_, row] = await env.inputs.rows(agent.id)
    assert slider["data"]["data"]["value"] == row.value == values[-1]
    # A leased item takes no merge: the agent has it already.
    await _change(env, agent.id, "target", 7)
    [late] = await _waiting(env, agent.id, 42)
    assert (late["data"]["data"]["value"], late["data"]["count"]) == (7, 1)


async def test_each_press_is_an_item_of_its_own(env: Env) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "cold", BUTTON)
    await _change(env, agent.id, "cold", None, user="ann")
    await _change(env, agent.id, "cold", None, user="bob")
    items = await _waiting(env, agent.id, 2)
    assert [i["data"]["data"]["user_name"] for i in items] == ["Ann", "Bob"]


async def test_nothing_replaces_a_press(env: Env) -> None:
    """A press and a later trigger must not cancel a press that waits."""
    agent = await env.machine_agent(
        concurrency={"max_unanswered": 1, "when_full": "replace_oldest"}
    )
    await _put(env, agent.id, "cold", BUTTON)
    await _change(env, agent.id, "cold", None)
    await _change(env, agent.id, "cold", None)
    assert len(await _waiting(env, agent.id, 2)) == 2


# --------------------------------------------------------- the refusals


async def test_a_refused_change_keeps_the_value_and_makes_no_item(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "target", TARGET)
    await env.call(agent.id, "POST", "/inputs/target/value", {"value": 20})
    [before] = await env.inputs.rows(agent.id)
    assert await _refused(env, agent.id, "target", 99) == "invalid_value"
    assert await _refused(env, agent.id, "other", 21) == "unknown_input"
    assert await _refused(env, "0" * 32, "target", 21) == "agent_not_found"

    with monkeypatch.context() as patch:
        patch.setattr(inbox_rows, "MAX_WAITING_INPUTS", 0)
        assert await _refused(env, agent.id, "target", 21) == "inbox_full"

    async def stopped(_request: Any) -> Any:
        msg = "the router is not running"
        raise RouterNotRunningError(msg)

    with monkeypatch.context() as patch:
        patch.setattr(env.inputs, "submit", stopped)
        with pytest.raises(RouterNotRunningError):
            await _change(env, agent.id, "target", 21)

    await env.h.agents.set_enabled(agent.id, False)
    assert await _refused(env, agent.id, "target", 21) == "agent_off"
    # Also when the value is the same: the person sees that nobody acts.
    assert await _refused(env, agent.id, "target", 20) == "agent_off"
    assert await env.inputs.rows(agent.id) == [before]
    rows = await env.db("SELECT COUNT(*) FROM machine_inbox")
    assert rows[0][0] == 0


async def test_the_changes_of_inputs_have_a_limit_of_their_own(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """They do not count against ``concurrency.max_unanswered``, and they do not take
    the room of another source."""
    monkeypatch.setattr(inbox_rows, "MAX_WAITING_INPUTS", 4)
    agent = await env.machine_agent(concurrency={"max_unanswered": 1})
    await _put(env, agent.id, "cold", {**BUTTON, "inbox": "people"})
    await _put(env, agent.id, "away", AWAY)
    for _ in range(3):
        await _change(env, agent.id, "cold", None)
    await _change(env, agent.id, "away", True)
    await _put_in(env, agent.id, 4)
    before = await env.inputs.rows(agent.id)
    # The limit counts all inboxes of the agent. The old value comes back.
    with pytest.raises(StoreError, match="changes wait for the agent") as err:
        await _change(env, agent.id, "cold", None)
    assert err.value.code == "inbox_full"
    assert await env.inputs.rows(agent.id) == before
    # A change that merges into a waiting one needs no room.
    await _change(env, agent.id, "away", False)
    # Another source still has its one place in the queue, and no more.
    request = InvocationRequest(agent_id=agent.id, source="schedule")
    first = await env.router.submit(request)
    await first.taken()
    refused = await (await env.router.submit(request)).result()
    assert refused.error_code == "queue_full"
    # The full queue of the other source stops no change.
    items = await env.read(agent.id, inbox="people", limit=100)
    await env.ack(agent.id, *[i["id"] for i in items])
    await _change(env, agent.id, "cold", None)


async def test_a_person_can_tick_many_items_before_the_agent_reads(env: Env) -> None:
    agent = await env.machine_agent(guardrails={"max_output_changes": 500})
    await _put(env, agent.id, "cold", BUTTON)
    for _ in range(MAX_WAITING_INPUTS):
        await _change(env, agent.id, "cold", None)
    assert await _refused(env, agent.id, "cold", None) == "inbox_full"


async def test_a_full_inbox_still_merges_and_never_drops_a_change(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "target", TARGET)
    await _put(env, agent.id, "cold", BUTTON)
    await _change(env, agent.id, "target", 20)
    await _put_in(env, agent.id, 1)
    monkeypatch.setattr(inbox_rows, "MAX_WAITING_INPUTS", 1)
    assert await _refused(env, agent.id, "cold", None) == "inbox_full"
    await _change(env, agent.id, "target", 21)

    # The inbox gets full after the app took the press: the item still goes in.
    async def room(_request: Any) -> None:
        return None

    monkeypatch.setattr(env.inputs, "room", room)
    await _change(env, agent.id, "cold", None)
    assert len(await _waiting(env, agent.id, 3)) == 2
    assert await env.db("SELECT * FROM machine_inbox_drops") == []


async def test_the_rate_bound_counts_the_changes_from_ha_apart(env: Env) -> None:
    now = [100.0]
    inputs = InputsComponent(clock=lambda: now[0])
    inputs.bind(env.h.db)
    inputs.submit, inputs.room = env.inputs.submit, env.inputs.room
    env.inputs = inputs
    agent = await env.machine_agent(
        guardrails={"max_output_changes": 3}, concurrency={"max_unanswered": 50}
    )
    await inputs.put(agent.id, parse_spec({**TARGET, "key": "target"}))
    for value in (6, 7, 8):
        await _change(env, agent.id, "target", value)
    assert await _refused(env, agent.id, "target", 9) == "rate_limited"
    # The agent can still set the value, and it has a bound of its own.
    for value in (10, 11, 12):
        await inputs.set_value(agent.id, "target", value)
    with pytest.raises(StoreError, match="at most 3"):
        await inputs.set_value(agent.id, "target", 13)
    now[0] += 61
    await _change(env, agent.id, "target", 9)


@pytest.mark.parametrize("cause", ["off", "inbox"])
async def test_a_failure_after_the_submit_is_a_refusal_too(
    env: Env, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    """The router took the change, but no item came into the inbox."""
    agent = await env.machine_agent()
    await _put(env, agent.id, "target", TARGET)
    await _change(env, agent.id, "target", 20)
    [item] = await _waiting(env, agent.id, 1)
    await env.ack(agent.id, item["id"])
    submit = env.inputs.submit
    assert submit is not None

    async def then_off(request: Any) -> Any:
        handle = await submit(request)
        await env.db("UPDATE agents SET enabled = 0")
        return handle

    async def broken(*_args: Any, **_fields: Any) -> Any:
        raise RuntimeError

    if cause == "off":
        monkeypatch.setattr(env.inputs, "submit", then_off)
    else:
        monkeypatch.setattr(inbox_rows.Inbox, "put", broken)
    code = await _refused(env, agent.id, "target", 22)
    assert code == {"off": "agent_off", "inbox": "runtime_unavailable"}[cause]
    [row] = await env.inputs.rows(agent.id)
    assert (row.value, row.user_name) == (20, item["data"]["data"]["user_name"])


async def test_a_closed_link_does_not_split_a_change(env: Env) -> None:
    """The link cancels its commands when it closes. The value and the item
    still agree."""
    agent = await env.machine_agent()
    await _put(env, agent.id, "away", AWAY)
    task = asyncio.create_task(_change(env, agent.id, "away", True))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    [item] = await _waiting(env, agent.id, 1)
    [row] = await env.inputs.rows(agent.id)
    assert item["data"]["data"]["value"] is row.value is True


# ------------------------------------------------- the rest of the app


async def test_the_user_deletes_an_input_and_an_agent_delete_takes_them(
    env: Env,
) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "away", AWAY)
    await _put(env, agent.id, "cold", BUTTON)
    env.inputs.entity_id = {f"{agent.id}_input_cold": "button.box_too_cold"}.get
    listed = await env.inputs.overview(agent.id)
    assert [i["entity_id"] for i in listed] == [None, "button.box_too_cold"]
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(env.inputs.routes())
    async with TestClient(TestServer(http.make_app())) as api:
        path = f"/api/agents/{agent.id}/inputs/away"
        response = await api.delete(path)
        assert (response.status, await response.json()) == (200, {"deleted": "away"})
        assert (await api.delete(path)).status == 404
        assert (await api.delete(path.replace(agent.id, "0" * 32))).status == 404
    assert [r.key for r in await env.inputs.rows(agent.id)] == ["cold"]
    await env.h.db.run(lambda c: delete_agent(c, agent.id))
    assert await env.inputs.rows(agent.id) == []


async def test_the_metadata_names_each_field_of_a_spec(env: Env) -> None:
    agent = await env.machine_agent()
    made = await _put(env, agent.id, "target", TARGET)
    assert set(_INPUT_FIELDS) <= set(made)


# ------------------------------------------- a change of the unit (TASK-279)

HEAT = {
    "name": "Heat",
    "platform": "number",
    "device_class": "temperature",
    "unit": "°C",
    "min": 0,
    "max": 200,
}


@pytest.mark.parametrize(
    ("old", "new"),
    [("°C", "°F"), (None, "°C"), ("°C", None)],
    ids=["changed", "first", "removed"],
)
@pytest.mark.parametrize("initial", [None, 68], ids=["no default", "with a default"])
async def test_a_new_unit_drops_the_number_that_a_person_set(
    env: Env, old: str | None, new: str | None, initial: int | None
) -> None:
    agent = await env.machine_agent()
    spec = {"name": "Level", "platform": "number", "min": 0, "max": 200}
    await _put(env, agent.id, "it", {**spec, "unit": old})
    await _change(env, agent.id, "it", 20)
    changed = {**spec, "unit": new, "initial": initial}
    body = await _put(env, agent.id, "it", changed)
    # The agent reads no value, not 0.
    assert (body["unit"], body["value"], body["value_at"]) == (new, initial, None)
    status, found = await env.call(agent.id, "GET", "/inputs")
    assert (status, found["inputs"][0]["value"]) == (200, initial)
    # One link form has the new unit and no old value.
    [sent] = await env.inputs.link_inputs(agent.id)
    assert (sent["unit"], sent["value"], sent["user_id"]) == (new, initial, None)


@pytest.mark.parametrize(
    "change",
    [{}, {"name": "Water", "icon": "mdi:water", "initial": 30}],
    ids=["same spec", "other options"],
)
async def test_the_same_unit_keeps_the_number(env: Env, change: dict[str, Any]) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "it", HEAT)
    await _change(env, agent.id, "it", 20)
    body = await _put(env, agent.id, "it", {**HEAT, **change})
    assert (body["value"], body["user_id"]) == (20, "ann")


@pytest.mark.parametrize("sent", ["°C", None], ids=["old unit", "no unit"])
async def test_a_late_number_in_another_unit_is_refused(
    env: Env, sent: str | None
) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "it", HEAT)
    await _change(env, agent.id, "it", 20)
    assert len(await _waiting(env, agent.id, 1)) == 1
    await env.read(agent.id)
    await _put(env, agent.id, "it", {**HEAT, "unit": "°F"})
    with pytest.raises(StoreError) as refused:
        await _change(env, agent.id, "it", 20, unit=(sent,))
    assert refused.value.code == "unit_changed"
    assert "°F" in refused.value.message
    [row] = await env.inputs.rows(agent.id)
    assert (row.value, row.value_at) == (None, None)
    assert await env.read(agent.id) == []


@pytest.mark.parametrize(
    ("unit", "sent"),
    [("m³", ("m3",)), ("°F", ("°F",)), (None, (None,)), ("°F", None)],
    ids=["other spelling", "same unit", "no unit", "older integration"],
)
async def test_a_number_in_the_unit_of_the_input_is_taken(
    env: Env, unit: str | None, sent: tuple[str | None] | None
) -> None:
    agent = await env.machine_agent()
    spec = {"name": "Level", "platform": "number", "min": 0, "max": 200}
    await _put(env, agent.id, "it", {**spec, "unit": unit})
    assert (await _change(env, agent.id, "it", 20, unit=sent))["status"] == "queued"


def test_the_command_input_reads_the_unit() -> None:
    command = {"agent_id": "a", "key": "it", "value": 1}
    assert parse_input(command).unit is None
    assert parse_input({**command, "unit": None}).unit == (None,)
    assert parse_input({**command, "unit": "kW"}).unit == ("kW",)
    with pytest.raises(LinkError):
        parse_input({**command, "unit": 1})


THERMOSTAT = {
    "name": "Heat",
    "platform": "climate",
    "hvac_modes": ["off", "heat", "heat_cool"],
    "target": "both",
    "unit": "°C",
    "min_temp": 0,
    "max_temp": 200,
}
SINGLE = {"target_temperature": 20}
RANGE = {"target_temperature_low": 18, "target_temperature_high": 22}


@pytest.mark.parametrize("patch", [SINGLE, RANGE], ids=["single", "range"])
async def test_a_late_temperature_in_another_unit_is_refused(
    env: Env, patch: dict[str, Any]
) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "it", THERMOSTAT)
    await _put(env, agent.id, "it", {**THERMOSTAT, "unit": "°F"})
    [before] = await env.inputs.rows(agent.id)
    with pytest.raises(StoreError) as refused:
        await _change(env, agent.id, "it", patch, unit=("°C",))
    assert refused.value.code == "unit_changed"
    [row] = await env.inputs.rows(agent.id)
    assert (row.value, row.value_at) == (before.value, before.value_at)
    assert await env.read(agent.id) == []


@pytest.mark.parametrize("patch", [SINGLE, RANGE], ids=["single", "range"])
@pytest.mark.parametrize(
    "sent", [("°C",), None], ids=["same unit", "older integration"]
)
async def test_a_temperature_in_the_unit_of_the_input_is_taken(
    env: Env, patch: dict[str, Any], sent: tuple[str] | None
) -> None:
    agent = await env.machine_agent()
    await _put(env, agent.id, "it", THERMOSTAT)
    reply = await _change(env, agent.id, "it", patch, unit=sent)
    assert reply["status"] == "queued"
    [row] = await env.inputs.rows(agent.id)
    assert patch.items() <= row.value.items()
