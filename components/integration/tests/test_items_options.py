"""The options of the managed inputs and outputs (TASK-272): the options of
each kind, the options of a managed device, and bad values.

These tests also run on HA Core 2026.11 (``tests/world.py``)."""

from __future__ import annotations

import time
from typing import Any

import pytest
from custom_components.hagent import values
from custom_components.hagent.const import DOMAIN
from homeassistant.const import (
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from .world import Json, World, item, problems, survives_garbage

TOTAL = item(
    "energy",
    "sensor",
    value=1234.5,
    unit="Wh",
    device_class="energy",
    state_class="total",
    options=None,
    suggested_display_precision=1,
    suggested_unit="kWh",
    last_reset="2026-01-01T00:00:00+01:00",
    attribution="Data of the meter",
    entity_category="diagnostic",
    available=True,
    enabled_default=True,
    visible_default=True,
    icon="mdi:flash",
    device=None,
    attributes={"source": "meter"},
)
ENUM = item("phase", "sensor", device_class="enum", options=["a", "b"], value="a")
HOME = item("home", "binary_sensor", device_class="occupancy", value=True)
BUTTON = item("press", "button", device_class="identify", entity_category="config")
SELECT = item("mode", "select", options=["eco", "comfort"], value="eco")
SWITCH = item("boost", "switch", device_class="outlet", value=True, assumed_state=True)
NUMBER = item(
    "target",
    "number",
    device_class="temperature",
    unit="°C",
    min=15,
    max=25,
    step=0.5,
    mode="box",
    value=20.5,
    assumed_state=True,
)
TEXT = item(
    "code",
    "text",
    mode="password",
    pattern=r"[A-Z]{2}\d+",
    min=0,
    max=20,
    value="AB12",
)


@pytest.mark.parametrize(
    ("kind", "good"),
    [
        ("output", TOTAL),
        ("output", ENUM),
        ("output", HOME),
        ("input", BUTTON),
        ("input", SELECT),
        ("input", SWITCH),
        ("input", NUMBER),
        ("input", TEXT),
    ],
    ids=lambda value: value["key"] if isinstance(value, dict) else value,
)
async def test_a_bad_option_or_value_stops_no_entity(
    world: World, caplog: pytest.LogCaptureFixture, kind: str, good: Json
) -> None:
    await survives_garbage(world, caplog, kind, good)


async def test_the_options_of_a_sensor(world: World) -> None:
    await world.push(outputs=[TOTAL])
    state = world.state("output", "sensor", "energy")
    # HA converts the value to the suggested unit.
    assert float(state.state) == 1.2345
    assert state.attributes["unit_of_measurement"] == "kWh"
    assert state.attributes["last_reset"] == "2025-12-31T23:00:00+00:00"
    assert state.attributes["attribution"] == "Data of the meter"
    assert state.attributes["source"] == "meter"
    entry = world.entry("output", "sensor", "energy")
    assert entry.entity_category is EntityCategory.DIAGNOSTIC
    before = entry.options["sensor"]["suggested_display_precision"]
    # A later change of the precision reaches HA too.
    await world.push(outputs=[TOTAL | {"suggested_display_precision": 0}])
    after = world.entry("output", "sensor", "energy").options["sensor"]
    assert after["suggested_display_precision"] == before - 1


@pytest.mark.parametrize(
    ("changes", "state"),
    [
        ({"device_class": "date", "value": "2026-03-04"}, "2026-03-04"),
        ({"device_class": "date", "value": "2026-3-4"}, STATE_UNKNOWN),
        (
            {"device_class": "timestamp", "value": "2026-03-04T10:00:00+02:00"},
            "2026-03-04T08:00:00+00:00",
        ),
        ({"device_class": "timestamp", "value": "2026-03-04T10:00"}, STATE_UNKNOWN),
        (
            {"device_class": "uptime", "value": "2026-03-04T10:00:00+00:00"},
            "2026-03-04T10:00:00+00:00",
        ),
        # The app took a number for it before revision 21.
        ({"device_class": "uptime", "value": 3600, "unit": "s"}, STATE_UNKNOWN),
        (
            {"state_class": "measurement_angle", "unit": "°", "value": 90},
            "90",
        ),
        # HA permits the state class only with its unit.
        ({"state_class": "measurement_angle", "unit": "%", "value": 90}, "90"),
        ({"unit": "W", "value": "12.5"}, "12.5"),
        ({"unit": "W", "value": "many"}, STATE_UNKNOWN),
    ],
)
async def test_the_value_of_a_sensor(
    world: World, caplog: pytest.LogCaptureFixture, changes: Json, state: str
) -> None:
    await world.push(outputs=[item("a", "sensor", **changes)])
    found = world.state("output", "sensor", "a")
    assert found.state == state
    angle = changes.get("unit") == "°"
    assert found.attributes.get("state_class") == (
        "measurement_angle" if angle else None
    )
    assert problems(caplog) == []


async def test_last_reset_goes_only_with_a_total(world: World) -> None:
    await world.push(outputs=[TOTAL | {"state_class": "total_increasing"}])
    state = world.state("output", "sensor", "energy")
    assert float(state.state) == 1.2345
    assert "last_reset" not in state.attributes


async def test_an_output_that_is_not_available(world: World) -> None:
    await world.push(outputs=[HOME])
    assert world.state("output", "binary_sensor", "home").state == "on"
    await world.push(outputs=[HOME | {"available": False}])
    assert world.state("output", "binary_sensor", "home").state == STATE_UNAVAILABLE
    await world.push(outputs=[HOME | {"available": True}])
    assert world.state("output", "binary_sensor", "home").state == "on"


async def test_the_category_follows_the_agent(world: World) -> None:
    def found(kind: str, platform: str, key: str) -> EntityCategory | None:
        return world.entry(kind, platform, key).entity_category

    # HA refuses a sensor with the category config.
    await world.push(
        inputs=[BUTTON], outputs=[HOME, ENUM | {"entity_category": "config"}]
    )
    assert found("input", "button", "press") is EntityCategory.CONFIG
    assert found("output", "binary_sensor", "home") is None
    assert found("output", "sensor", "phase") is None
    assert world.state("output", "sensor", "phase").state == "a"
    await world.push(
        inputs=[BUTTON | {"entity_category": None}],
        outputs=[HOME | {"entity_category": "diagnostic"}],
    )
    assert found("input", "button", "press") is None
    assert found("output", "binary_sensor", "home") is EntityCategory.DIAGNOSTIC


async def test_the_defaults_count_only_at_the_first_registration(
    world: World,
) -> None:
    hidden = SELECT | {"visible_default": False}
    disabled = SWITCH | {"enabled_default": False}
    await world.push(inputs=[hidden, disabled], outputs=[])
    entry = world.entry("input", "select", "mode")
    assert entry.hidden_by is er.RegistryEntryHider.INTEGRATION
    entry = world.entry("input", "switch", "boost")
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert world.hass.states.get(entry.entity_id) is None
    # The choice of the person stays when the agent changes the default.
    await world.push(inputs=[SELECT, SWITCH])
    assert world.entry("input", "select", "mode").hidden_by is not None
    assert world.entry("input", "switch", "boost").disabled_by is not None


async def test_the_options_of_a_number(world: World) -> None:
    await world.push(inputs=[NUMBER])
    state = world.state("input", "number", "target")
    assert state.state == "20.5"
    assert state.attributes["device_class"] == "temperature"
    assert state.attributes["mode"] == "box"
    assert state.attributes["assumed_state"] is True
    # HA does not permit the unit with the device class.
    await world.push(inputs=[NUMBER | {"unit": "kg"}])
    state = world.state("input", "number", "target")
    assert state.attributes.get("device_class") is None
    assert state.attributes["unit_of_measurement"] == "kg"


async def test_a_number_in_the_other_unit_system(world: World) -> None:
    world.hass.config.units = US_CUSTOMARY_SYSTEM
    await world.push(inputs=[NUMBER])
    state = world.state("input", "number", "target")
    assert state.attributes["unit_of_measurement"] == "°F"
    assert float(state.state) == 68.9
    assert await world.sent("number", "set_value", "target", {"value": 70}) == 21.1111


async def test_the_options_of_a_text(world: World) -> None:
    await world.push(inputs=[TEXT])
    state = world.state("input", "text", "code")
    assert state.state == "AB12"
    assert state.attributes["mode"] == "password"
    assert state.attributes["pattern"] == r"[A-Z]{2}\d+"
    assert await world.sent("text", "set_value", "code", {"value": "XY7"}) == "XY7"
    # HA 2026.10 raises a plain ``ValueError``.
    with pytest.raises((HomeAssistantError, ValueError)):
        await world.call("text", "set_value", "code", {"value": "7"})
    # HA itself matches only the start of the value.
    with pytest.raises(HomeAssistantError, match="full pattern") as caught:
        await world.call("text", "set_value", "code", {"value": "AB12 secret"})
    assert "secret" not in str(caught.value)


async def test_a_bad_password_value_reaches_no_log(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """HA raises for a value that does not fit, with the value in the text."""
    for bad in ("", "secret-9", "AB12 secret-9", "AB" + "9" * 30):
        await world.push(inputs=[TEXT | {"value": bad}])
        assert world.state("input", "text", "code").state == STATE_UNKNOWN
    assert "secret-9" not in caplog.text
    assert problems(caplog) == []


@pytest.mark.parametrize(
    "pattern",
    [
        "abc",
        r"\d{4}-\d{2}",
        r"[^\s/]+@[\w.-]+",
        r"[A-Z]{2}\d{1,3}",
        r"\+\.\\",
        ".*",
        "é?",
        r"\_a--b&&~~",
        r"[\-\~]{1,255}",
    ],
)
def test_a_pattern_of_the_grammar_passes(pattern: str) -> None:
    assert values.safe_pattern(pattern) == pattern


@pytest.mark.parametrize(
    "pattern",
    [
        "(a)",
        "a|b",
        "^a$",
        r"\1",
        r"\b",
        "a**",
        "a+?",
        "a{2}{3}",
        "a?a?a?",
        "a*b*c*",
        "a{0,1}b?c+",
        "[a",
        "[[a]",
        "[a--b]",
        "[z-a]",
        "a{3,1}",
        "a{,3}",
        "a{0}",
        "a{256}",
        "\\",
        "*",
        "a" * 101,
        "",
        None,
        5,
    ],
)
def test_another_pattern_is_dropped(pattern: Any) -> None:
    assert values.safe_pattern(pattern) is None


def test_the_worst_patterns_are_fast() -> None:
    """HA matches a pattern in its event loop. The slowest patterns of the
    grammar fail on the last character of the longest text."""
    import re  # noqa: PLC0415

    for pattern in ("a*a*b", r"\w*\w*" + "a" * 90 + "b", ".*[^b]*" + "a" * 90 + "b"):
        assert values.safe_pattern(pattern) == pattern
        start = time.perf_counter()
        assert re.fullmatch(pattern, "a" * 255) is None
        assert time.perf_counter() - start < 0.25


DEVICE: Json = {
    "key": "meter",
    "name": "Meter",
    "suggested_area": None,
    "model": "Model",
    "manufacturer": "Maker",
    "model_id": "M-1",
    "sw_version": "1.2",
    "hw_version": "3",
    "serial_number": "S-4",
    "configuration_url": "https://meter.example/setup",
}


def device(world: World) -> dr.DeviceEntry:
    ident = (DOMAIN, f"{world.agent_id}_device_meter")
    [found] = dr.async_get(world.hass).async_get_devices(identifiers={ident})
    return found


async def test_the_options_of_a_managed_device(world: World) -> None:
    names = [n for n in DEVICE if n not in {"key", "suggested_area"}]
    await world.push(outputs=[HOME | {"device": "meter"}], devices=[DEVICE])
    assert {n: getattr(device(world), n) for n in names} == {
        n: DEVICE[n] for n in names
    }
    assert world.entry("output", "binary_sensor", "home").device_id == device(world).id
    # A field that the agent drops goes, also with a new entity on the device.
    plain = {"key": "meter", "name": "Meter", "suggested_area": None, "model": None}
    await world.push(
        outputs=[HOME | {"device": "meter"}, ENUM | {"device": "meter"}],
        devices=[plain],
    )
    found = device(world)
    assert (found.manufacturer, found.model) == ("hagent", "Agent device")
    assert (found.model_id, found.sw_version, found.hw_version) == (None, None, None)
    assert (found.serial_number, found.configuration_url) == (None, None)


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "ftp://meter.example",
        "https://",
        "https://user:secret@meter.example",
        "https://user@meter.example",
        "http://[bad",
        "http://meter.example:port",
        "http://meter.example/" + "a" * 500,
        7,
        {"a": 1},
    ],
)
async def test_a_bad_device_url_keeps_the_link(
    world: World, caplog: pytest.LogCaptureFixture, url: Any
) -> None:
    """HA raises for such a URL."""
    bad = DEVICE | {"configuration_url": url, "serial_number": [1]}
    await world.push(outputs=[HOME | {"device": "meter"}], devices=[bad])
    assert device(world).configuration_url is None
    assert device(world).serial_number is None
    assert problems(caplog) == []


async def test_a_key_with_the_text_of_the_other_kind(world: World) -> None:
    """The unique ID of the input ``x_output_y`` holds ``_output_``."""
    await world.push(
        inputs=[SWITCH | {"key": "x_output_y"}], outputs=[HOME | {"key": "x_input_y"}]
    )
    await world.push(
        inputs=[SWITCH | {"key": "x_output_y"}], outputs=[HOME | {"key": "x_input_y"}]
    )
    assert world.state("input", "switch", "x_output_y").state == "on"
    assert world.state("output", "binary_sensor", "x_input_y").state == "on"


async def test_a_key_that_comes_back_as_another_kind(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    await world.push(inputs=[SELECT], outputs=[HOME])
    await world.push(
        inputs=[item("mode", "text", value="eco")],
        outputs=[item("home", "sensor", value="here")],
    )
    assert world.entity_id("input", "select", "mode") is None
    assert world.entity_id("output", "binary_sensor", "home") is None
    assert world.state("input", "text", "mode").state == "eco"
    assert world.state("output", "sensor", "home").state == "here"
    await world.push(inputs=[SELECT], outputs=[HOME])
    assert world.entity_id("input", "text", "mode") is None
    assert world.state("input", "select", "mode").state == "eco"
    assert world.state("output", "binary_sensor", "home").state == "on"
    assert problems(caplog) == []


def test_a_lone_surrogate_does_not_reach_the_parser_of_ha() -> None:
    assert values.parse_datetime("\ud800") is None
    assert values.parse_date("\ud800" * 10) is None
    assert values.parse_time("\ud800") is None


def test_the_json_of_the_link_holds_only_what_ha_can_encode() -> None:
    text = r'{"a": NaN, "b": [-Infinity, "\ud800"], "c": "\ud83d\ude00"}'
    assert values.decode_json(text) == {"a": None, "b": [None, "?"], "c": "😀"}
    with pytest.raises(ValueError, match="levels"):
        values.decode_json("[" * 200_000)
