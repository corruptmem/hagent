"""Tests of the managed input entities (link revision 4, TASK-83, TASK-271).

A fake app sends agent snapshots with the field ``inputs``. The tests
check that each kind appears under the agent device with a fixed unique
ID, that each change sends one ``input`` command with the value and the
user who acted, and that a removed declaration removes its entity.
"""

from __future__ import annotations

from typing import Any

import pytest
from custom_components.hagent import const
from custom_components.hagent.const import DOMAIN
from homeassistant.auth.models import User
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Context, HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .conftest import FakeApp, agent, messages, setup_entry, wait_for

AGENT = "agent-1"
SPEC_NONE = {
    "icon": None,
    "device_class": None,
    "options": None,
    "min": None,
    "max": None,
    "step": None,
    "unit": None,
    "mode": None,
    "value": None,
    "value_at": None,
    "user_id": None,
    "context_id": None,
}


@pytest.fixture(autouse=True)
def fast_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(const, "BACKOFF_INITIAL", 0.05)
    monkeypatch.setattr(const, "BACKOFF_MAX", 0.1)


def item(key: str, platform: str, **changes: Any) -> dict[str, Any]:
    return {
        **SPEC_NONE,
        "key": key,
        "name": key.title(),
        "platform": platform,
    } | changes


COLD = messages()["agent"]["agent"]["inputs"][0]
MODE = item("mode", "select", options=["eco", "comfort"], value="eco")
TARGET = item("target", "number", min=15.0, max=25.0, step=0.5, unit="°C", value=20)
NOTE = item("note", "text", min=0, max=40, value="")
BOOST = item("boost", "switch", value=False)
ALL = [COLD, MODE, TARGET, NOTE, BOOST]


def input_entity(hass: HomeAssistant, platform: str, key: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{AGENT}_input_{key}"
    )


def state_of(hass: HomeAssistant, platform: str, key: str) -> State | None:
    eid = input_entity(hass, platform, key)
    return None if eid is None else hass.states.get(eid)


def value(hass: HomeAssistant, platform: str, key: str) -> str | None:
    current = state_of(hass, platform, key)
    return None if current is None else current.state


async def _ready(hass: HomeAssistant, fake_app: FakeApp, inputs: list[Any]) -> None:
    fake_app.revision = 4
    fake_app.agents = [agent(inputs=inputs)]

    async def answer(_command: dict[str, Any]) -> dict[str, Any]:
        reply: dict[str, Any] = messages()["input_response"]
        return reply

    fake_app.handlers["input"] = answer
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: value(hass, "switch", "boost") == "off")


async def test_inputs_appear_under_the_agent_device(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    await _ready(hass, fake_app, ALL)
    device = dr.async_get(hass).async_get_devices(identifiers={(DOMAIN, AGENT)})[0]
    for platform, key in [
        ("button", "too_cold"),
        ("select", "mode"),
        ("number", "target"),
        ("text", "note"),
        ("switch", "boost"),
    ]:
        eid = input_entity(hass, platform, key)
        assert eid is not None, key
        entry = er.async_get(hass).async_get(eid)
        assert entry is not None
        assert entry.device_id == device.id
    cold = state_of(hass, "button", "too_cold")
    assert cold is not None
    assert cold.attributes["friendly_name"] == "Heating Too cold"
    assert cold.attributes["icon"] == "mdi:snowflake"
    mode = state_of(hass, "select", "mode")
    assert mode is not None
    assert mode.state == "eco"
    assert mode.attributes["options"] == ["eco", "comfort"]
    target = state_of(hass, "number", "target")
    assert target is not None
    assert float(target.state) == 20
    assert target.attributes["min"] == 15
    assert target.attributes["max"] == 25
    assert target.attributes["step"] == 0.5
    assert target.attributes["unit_of_measurement"] == "°C"
    note = state_of(hass, "text", "note")
    assert note is not None
    assert note.attributes["max"] == 40
    # The enabled switch of the agent stays beside the input switch.
    assert er.async_get(hass).async_get_entity_id("switch", DOMAIN, f"{AGENT}_enabled")


@pytest.mark.parametrize(
    ("domain", "service", "data", "key", "sent"),
    [
        ("button", "press", {}, "too_cold", None),
        ("select", "select_option", {"option": "comfort"}, "mode", "comfort"),
        ("number", "set_value", {"value": 21.5}, "target", 21.5),
        ("number", "set_value", {"value": 22}, "target", 22),
        ("text", "set_value", {"value": "window open"}, "note", "window open"),
        ("switch", "turn_on", {}, "boost", True),
        ("switch", "turn_off", {}, "boost", False),
    ],
)
async def test_each_change_sends_one_input_command_with_the_user(  # noqa: PLR0913, PLR0917
    hass: HomeAssistant,
    fake_app: FakeApp,
    hass_admin_user: User,
    domain: str,
    service: str,
    data: dict[str, Any],
    key: str,
    sent: Any,
) -> None:
    """A person who is not an admin can use an input (docs/link.md, "Who
    can call an agent"). The command names the user and the context."""
    await _ready(hass, fake_app, ALL)
    # The admin user is the owner, so the next user is a plain user.
    user = await hass.auth.async_create_user("Person", group_ids=["system-users"])
    assert hass_admin_user.is_admin
    assert not user.is_admin
    context = Context(user_id=user.id)
    eid = input_entity(hass, domain, key)
    await hass.services.async_call(
        domain, service, {"entity_id": eid, **data}, blocking=True, context=context
    )
    commands = [c for c in fake_app.commands if c["type"] == "input"]
    assert len(commands) == 1
    [command] = commands
    assert command["agent_id"] == AGENT
    assert command["key"] == key
    assert command["value"] == sent
    assert type(command["value"]) is type(sent)
    assert (command["user_id"], command["user_name"]) == (user.id, "Person")
    assert command["context_id"] == context.id


async def test_an_automation_sends_no_user(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    await _ready(hass, fake_app, ALL)
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": input_entity(hass, "button", "too_cold")},
        blocking=True,
    )
    [command] = [c for c in fake_app.commands if c["type"] == "input"]
    assert (command["user_id"], command["user_name"]) == (None, None)


async def test_a_refused_change_raises_an_ha_error(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    await _ready(hass, fake_app, ALL)

    async def refuse(_command: dict[str, Any]) -> dict[str, Any]:
        return {
            "type": "response",
            "success": False,
            "error": {"code": "invalid_value", "message": "mode: not an option"},
        }

    fake_app.handlers["input"] = refuse
    with pytest.raises(HomeAssistantError, match="not an option"):
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": input_entity(hass, "select", "mode"), "option": "comfort"},
            blocking=True,
        )
    # The app holds the value: HA keeps showing the old one.
    assert value(hass, "select", "mode") == "eco"


async def test_a_press_that_the_router_refuses_raises_an_ha_error(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """The app stores the change, but the router refuses the invocation at
    once. A press has no value, so HA shows the error to the person."""
    await _ready(hass, fake_app, ALL)
    sent: list[dict[str, Any]] = []

    async def agent_off(command: dict[str, Any]) -> dict[str, Any]:
        sent.append(command)
        return {
            "type": "response",
            "success": True,
            "data": {
                "invocation_id": "inv-1",
                "status": "error",
                "result": None,
                "writes": [],
                "path": None,
                "cost_usd": 0.0,
                "error": {"code": "agent_off", "message": "the agent is off"},
            },
        }

    fake_app.handlers["input"] = agent_off
    with pytest.raises(HomeAssistantError, match="agent_off"):
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": input_entity(hass, "button", "too_cold")},
            blocking=True,
        )
    assert len(sent) == 1


async def test_the_first_snapshot_after_a_restart_has_no_old_context(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    """The stored context belongs to the last change. The state that a new
    entity writes from its first snapshot is no new action."""
    changed = MODE | {
        "value": "comfort",
        "value_at": "2026-01-01T09:00:00+00:00",
        "user_id": "0123456789abcdef0123456789abcdef",
        "context_id": "01JZZZZZZZZZZZZZZZZZZZZZZZ",
    }
    await _ready(hass, fake_app, [COLD, changed, TARGET, NOTE, BOOST])
    mode = state_of(hass, "select", "mode")
    assert mode is not None
    assert mode.state == "comfort"
    assert mode.context.id != "01JZZZZZZZZZZZZZZZZZZZZZZZ"
    assert mode.context.user_id is None


async def test_a_new_value_shows_with_the_context_of_the_change(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    await _ready(hass, fake_app, ALL)
    changed = MODE | {
        "value": "comfort",
        "value_at": "2026-01-01T09:00:00+00:00",
        "user_id": "0123456789abcdef0123456789abcdef",
        "context_id": "01JZZZZZZZZZZZZZZZZZZZZZZZ",
    }
    inputs = [COLD, changed, TARGET, NOTE, BOOST]
    await fake_app.push({"type": "agent", "agent": agent(inputs=inputs)})
    await wait_for(hass, lambda: value(hass, "select", "mode") == "comfort")
    mode = state_of(hass, "select", "mode")
    assert mode is not None
    assert mode.context.id == "01JZZZZZZZZZZZZZZZZZZZZZZZ"
    assert mode.context.user_id == "0123456789abcdef0123456789abcdef"


async def test_a_removed_declaration_removes_its_entity_only(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    await _ready(hass, fake_app, ALL)
    unique = f"{AGENT}_input_boost"
    await fake_app.push({"type": "agent", "agent": agent(inputs=[COLD, MODE])})
    await wait_for(hass, lambda: input_entity(hass, "switch", "boost") is None)
    assert input_entity(hass, "number", "target") is None
    assert input_entity(hass, "text", "note") is None
    assert value(hass, "select", "mode") == "eco"
    assert er.async_get(hass).async_get_entity_id("switch", DOMAIN, f"{AGENT}_enabled")
    # The same key comes back with the same unique ID, and so the same
    # entity ID.
    await fake_app.push({"type": "agent", "agent": agent(inputs=ALL)})
    await wait_for(hass, lambda: value(hass, "switch", "boost") == "off")
    assert er.async_get(hass).async_get_entity_id("switch", DOMAIN, unique) == (
        "switch.heating_boost"
    )


async def test_entity_ids_stay_across_a_reconnect_and_stale_inputs_go(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    await _ready(hass, fake_app, ALL)
    before = {
        key: input_entity(hass, platform, key)
        for platform, key in [("select", "mode"), ("button", "too_cold")]
    }
    fake_app.agents = [agent(inputs=[COLD, MODE])]
    await fake_app.drop()
    await wait_for(hass, lambda: input_entity(hass, "switch", "boost") is None)
    await wait_for(hass, lambda: value(hass, "select", "mode") == "eco")
    after = {
        key: input_entity(hass, platform, key)
        for platform, key in [("select", "mode"), ("button", "too_cold")]
    }
    assert after == before
    assert er.async_get(hass).async_get_entity_id("switch", DOMAIN, f"{AGENT}_enabled")


async def test_a_snapshot_without_inputs_keeps_the_entities(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    await _ready(hass, fake_app, ALL)
    snapshot = agent()
    del snapshot["inputs"]
    await fake_app.push({"type": "agent", "agent": snapshot})
    await hass.async_block_till_done()
    assert value(hass, "select", "mode") == "eco"
    assert value(hass, "switch", "boost") == "off"


async def test_inputs_are_unavailable_while_the_link_is_down(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    await _ready(hass, fake_app, ALL)
    port = fake_app.port
    await fake_app.stop()
    await wait_for(hass, lambda: value(hass, "select", "mode") == STATE_UNAVAILABLE)
    fake_app.port = port
    await fake_app.start()
    await wait_for(hass, lambda: value(hass, "select", "mode") == "eco")


async def test_an_input_without_a_value_is_unknown(
    hass: HomeAssistant, fake_app: FakeApp
) -> None:
    await _ready(hass, fake_app, [item("mode", "select", options=["a"]), BOOST])
    assert value(hass, "select", "mode") == STATE_UNKNOWN
