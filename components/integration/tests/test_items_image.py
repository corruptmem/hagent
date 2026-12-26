"""The image output (TASK-272).

These tests also run on HA Core 2026.11 (``tests/world.py``)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
from typing import Any

import pytest
from custom_components.hagent.image import MAX_IMAGE_BYTES, image_type
from homeassistant.components.image import async_get_image
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.exceptions import HomeAssistantError

from .world import GARBAGE, Json, World, item, problems, survives_garbage

PNG = b"\x89PNG\r\n\x1a\n first"
GIF = b"GIF89a second"


def value(content: bytes, kind: str = "image/png") -> Json:
    return {
        "sha256": hashlib.sha256(content).hexdigest(),
        "content_type": kind,
        "size": len(content),
    }


def reply(content: bytes, kind: str = "image/png") -> Json:
    return {
        "sha256": hashlib.sha256(content).hexdigest(),
        "content_type": kind,
        "data": base64.b64encode(content).decode(),
    }


PLOT = item("plot", "image", value=value(PNG), attributes={"access_token": "x", "a": 1})


def entity(world: World) -> Any:
    components: Any = world.hass.data["entity_components"]
    return components["image"].get_entity(world.entity_id("output", "image", "plot"))


async def test_a_bad_image_stops_no_entity(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    await survives_garbage(world, caplog, "output", PLOT)
    bad = [
        PLOT | {"key": f"bad_{name}_{number}", "value": PLOT["value"] | {name: found}}
        for name in PLOT["value"]
        for number, found in enumerate(GARBAGE)
    ]
    await world.push(outputs=[*bad, PLOT])
    for each in bad:
        world.state("output", "image", each["key"])
    assert problems(caplog) == []


async def test_an_image_shows_its_time_and_its_bytes(world: World) -> None:
    await world.push(outputs=[PLOT])
    state = world.state("output", "image", "plot")
    assert state.state == "2026-01-01T08:00:00+00:00"
    assert state.attributes["access_token"] != "x"
    assert state.attributes["a"] == 1
    # A snapshot alone asks for no bytes.
    assert world.commands == []
    world.reply = reply(PNG)
    image = entity(world)
    # Two requests at the same time, and a later one: one command.
    both = await asyncio.gather(image.async_image(), image.async_image())
    assert list(both) == [PNG, PNG]
    assert await image.async_image() == PNG
    assert image.content_type == "image/png"
    [command] = world.commands
    assert command["type"] == "output_image"
    assert (command["agent_id"], command["key"]) == ("agent-1", "plot")
    assert command["sha256"] == PLOT["value"]["sha256"]


async def test_ha_reads_the_bytes_and_their_type(world: World) -> None:
    """HA reads the type after the bytes, and it checks the type."""
    gif = value(GIF, "image/gif")
    await world.push(outputs=[PLOT | {"value": gif}])
    world.reply = reply(GIF, "image/gif")
    entity_id = world.state("output", "image", "plot").entity_id
    found = await async_get_image(world.hass, entity_id)
    assert (found.content, found.content_type) == (GIF, "image/gif")
    world.reply = None
    await world.push(outputs=[PLOT])
    with pytest.raises(HomeAssistantError):
        await async_get_image(world.hass, entity_id)


async def test_a_new_image_replaces_the_bytes(world: World) -> None:
    await world.push(outputs=[PLOT])
    world.reply = reply(PNG)
    assert await entity(world).async_image() == PNG
    later = {"value": value(GIF, "image/gif"), "value_at": "2026-01-02T08:00:00+00:00"}
    await world.push(outputs=[PLOT | later])
    assert world.state("output", "image", "plot").state == "2026-01-02T08:00:00+00:00"
    world.reply = reply(GIF, "image/gif")
    assert await entity(world).async_image() == GIF
    assert entity(world).content_type == "image/gif"
    assert len(world.commands) == 2


async def test_bytes_that_are_not_the_image_do_not_show(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    await world.push(outputs=[PLOT])
    good = reply(PNG)
    wrong = [
        *GARBAGE,
        *(good | {"data": found} for found in GARBAGE),
        reply(GIF),
        good | {"data": good["data"] + "!"},
    ]
    for found in wrong:
        world.reply = found
        assert await entity(world).async_image() is None
    world.error = ("not_found", "a newer image is there")
    assert await entity(world).async_image() is None
    world.error = None
    # The next request asks again.
    world.reply = good
    assert await entity(world).async_image() == PNG
    assert problems(caplog) == []


@pytest.mark.parametrize(
    "content",
    [b"<svg xmlns='http://www.w3.org/2000/svg'/>", PNG.ljust(MAX_IMAGE_BYTES + 1)],
    ids=["svg", "large"],
)
async def test_a_wrong_kind_of_bytes_does_not_show(
    world: World, content: bytes
) -> None:
    await world.push(outputs=[PLOT | {"value": value(content)}])
    world.reply = reply(content)
    assert await entity(world).async_image() is None


async def test_the_largest_image_shows(world: World) -> None:
    content = PNG.ljust(MAX_IMAGE_BYTES)
    await world.push(outputs=[PLOT | {"value": value(content)}])
    world.reply = reply(content)
    assert await entity(world).async_image() == content


async def test_an_image_without_a_value(world: World) -> None:
    await world.push(outputs=[PLOT | {"value": None, "value_at": None}])
    assert world.state("output", "image", "plot").state == STATE_UNKNOWN
    assert await entity(world).async_image() is None
    assert world.commands == []
    await world.push(outputs=[PLOT | {"available": False}])
    assert world.state("output", "image", "plot").state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("content", "kind"),
    [
        (PNG, "image/png"),
        (GIF, "image/gif"),
        (b"\xff\xd8\xff\xe0", "image/jpeg"),
        (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"),
        (b"RIFF\x00\x00\x00\x00WAVE", None),
        (b"", None),
    ],
)
def test_the_type_comes_from_the_bytes(content: bytes, kind: str | None) -> None:
    assert image_type(content) == kind
