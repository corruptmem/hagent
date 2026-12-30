"""Tests of the managed input entities against HA Core 2026.11.1 (TASK-83).

No released pytest-homeassistant-custom-component supports HA Core 2026.11
yet. These tests therefore call each entity directly, with a fake runtime
in place of the link. The tests in tests/ cover the link and the HA set-up.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
from custom_components.hagent.button import HagentInputButton
from custom_components.hagent.link import LinkCommandError
from custom_components.hagent.number import HagentInputNumber
from custom_components.hagent.runtime import AgentIndex, index_agent
from custom_components.hagent.select import HagentInputSelect
from custom_components.hagent.switch import HagentInputSwitch
from custom_components.hagent.text import HagentInputText
from homeassistant.components.button import ButtonDeviceClass
from homeassistant.components.number import NumberMode
from homeassistant.components.switch import SwitchDeviceClass
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError

AGENT = "agent-1"
QUEUED = {"invocation_id": "i", "status": "queued"}
USER = "0123456789abcdef0123456789abcdef"


def item(key: str, platform: str, **changes: Any) -> dict[str, Any]:
    return {
        "key": key,
        "name": key.title(),
        "platform": platform,
        "icon": None,
        "value": None,
        "value_at": None,
        "user_id": None,
        "context_id": None,
    } | changes


INPUTS = [
    item("too_cold", "button", icon="mdi:snowflake", device_class="identify"),
    item("mode", "select", options=["eco", "comfort"], value="eco"),
    item(
        "target",
        "number",
        min=15.0,
        max=25.0,
        step=0.5,
        unit="°C",
        mode="slider",
        value=20,
    ),
    item("note", "text", min=0, max=40, value="window open"),
    item("boost", "switch", device_class="outlet", value=True),
]


class FakeRuntime:
    """The parts of ``HagentRuntime`` that the input entities use."""

    def __init__(self, reply: Any = QUEUED) -> None:
        self.agents = {
            AGENT: {"id": AGENT, "name": "Heating", "version": 1, "inputs": INPUTS}
        }
        self.hub_identifier = ("hagent", "app_entry")
        self.connected = True
        self.reply = reply
        self.calls: list[
            tuple[str, str, Any, Context | None, Mapping[str, Any] | None]
        ] = []

    def index(self, agent: Mapping[str, Any]) -> AgentIndex:
        return index_agent(agent)

    def current(self, agent_id: str, items: str) -> bool:
        return items in self.agents.get(agent_id, {})

    def output_name(
        self, agent: Mapping[str, Any], item: Mapping[str, Any], unique_id: str
    ) -> str:
        assert unique_id == f"{agent['id']}_input_{item['key']}"
        return str(item["name"])

    async def set_input(
        self,
        agent_id: str,
        key: str,
        value: Any,
        context: Context | None,
        fields: Mapping[str, Any] | None = None,
    ) -> Any:
        self.calls.append((agent_id, key, value, context, fields))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def test_each_kind_shows_the_spec_and_the_value_of_the_app() -> None:
    runtime: Any = FakeRuntime()
    button = HagentInputButton(runtime, AGENT, "too_cold")
    assert button.unique_id == f"{AGENT}_input_too_cold"
    assert button.available
    assert button.name == "Too_Cold"
    assert button.icon == "mdi:snowflake"
    assert button.device_class is ButtonDeviceClass.IDENTIFY

    select = HagentInputSelect(runtime, AGENT, "mode")
    assert select.options == ["eco", "comfort"]
    assert select.current_option == "eco"

    number = HagentInputNumber(runtime, AGENT, "target")
    assert number.native_value == 20.0
    assert (number.native_min_value, number.native_max_value) == (15.0, 25.0)
    assert number.native_step == 0.5
    assert number.native_unit_of_measurement == "°C"
    assert number.mode is NumberMode.SLIDER

    text = HagentInputText(runtime, AGENT, "note")
    assert text.native_value == "window open"
    assert (text.native_min, text.native_max) == (0, 40)

    switch = HagentInputSwitch(runtime, AGENT, "boost")
    assert switch.is_on is True
    assert switch.device_class is SwitchDeviceClass.OUTLET


def test_an_input_is_unavailable_without_the_link_or_the_declaration() -> None:
    runtime: Any = FakeRuntime()
    switch = HagentInputSwitch(runtime, AGENT, "boost")
    gone = HagentInputSwitch(runtime, AGENT, "missing")
    assert not gone.available
    runtime.connected = False
    assert not switch.available


async def test_each_kind_sends_its_value_with_the_context() -> None:
    runtime: Any = FakeRuntime()
    context = Context(user_id=USER)
    button = HagentInputButton(runtime, AGENT, "too_cold")
    select = HagentInputSelect(runtime, AGENT, "mode")
    number = HagentInputNumber(runtime, AGENT, "target")
    text = HagentInputText(runtime, AGENT, "note")
    switch = HagentInputSwitch(runtime, AGENT, "boost")
    for entity in (button, select, number, text, switch):
        entity.async_set_context(context)
    await button.async_press()
    await select.async_select_option("comfort")
    await number.async_set_native_value(21.5)
    await number.async_set_native_value(22.0)
    await text.async_set_value("door open")
    await switch.async_turn_off()
    await switch.async_turn_on()
    assert [(c[1], c[2]) for c in runtime.calls] == [
        ("too_cold", None),
        ("mode", "comfort"),
        ("target", 21.5),
        ("target", 22),
        ("note", "door open"),
        ("boost", False),
        ("boost", True),
    ]
    assert all(c[0] == AGENT and c[3] is context for c in runtime.calls)
    # Only a number names its unit (link revision 23).
    units = [c[4] for c in runtime.calls]
    assert units == [
        {"unit": "°C"} if c[1] == "target" else None for c in runtime.calls
    ]


@pytest.mark.parametrize(
    ("reply", "match"),
    [
        (LinkCommandError("invalid_value", "mode: not an option"), "not an option"),
        (
            {
                "invocation_id": "i",
                "status": "error",
                "error": {"code": "agent_off", "message": "the agent is off"},
            },
            "agent_off",
        ),
    ],
)
async def test_a_refusal_raises_an_ha_error(reply: Any, match: str) -> None:
    runtime: Any = FakeRuntime(reply)
    button = HagentInputButton(runtime, AGENT, "too_cold")
    with pytest.raises(HomeAssistantError, match=match):
        await button.async_press()
    assert len(runtime.calls) == 1
