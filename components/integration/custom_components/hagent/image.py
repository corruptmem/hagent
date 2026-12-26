"""The managed images of agents (TASK-272).

A snapshot holds the hash, the type and the size of an image, never the bytes.
The entity asks the app for the bytes when HA wants to show them, checks them,
and keeps the newest ones.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import HagentConfigEntry, HagentOutputEntity, setup_output_platform
from .link import LinkError
from .runtime import HagentRuntime
from .values import parse_datetime

MAX_IMAGE_BYTES = 4 * 1024 * 1024
# The length of the base64 text of the largest image.
MAX_IMAGE_TEXT = (MAX_IMAGE_BYTES + 2) // 3 * 4
# The type that HA shows before the first bytes.
DEFAULT_TYPE = "image/png"

_HASH = re.compile(r"[0-9a-f]{64}")
_RIFF_HEAD = 12


@dataclass(frozen=True)
class Picture:
    """Checked bytes of an image."""

    sha256: str
    content_type: str
    content: bytes


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add an image entity for each managed image output."""
    setup_output_platform(hass, entry, async_add_entities, "image", HagentOutputImage)


def image_type(content: bytes) -> str | None:
    """The type of an image from its first bytes. ``None`` for a type that
    the link does not have. SVG is not permitted: it can hold a script."""
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if content[:4] == b"RIFF" and content[8:_RIFF_HEAD] == b"WEBP":
        return "image/webp"
    return None


def read_picture(data: Any, sha256: str) -> Picture | None:
    """The bytes of a response of the app, or ``None`` if they are not the
    image ``sha256``. The type comes from the bytes."""
    encoded = data.get("data") if isinstance(data, dict) else None
    if not isinstance(encoded, str) or len(encoded) > MAX_IMAGE_TEXT:
        return None
    try:
        content = base64.b64decode(encoded, validate=True)
    except binascii.Error, ValueError:
        return None
    found = image_type(content)
    if (
        found is None
        or len(content) > MAX_IMAGE_BYTES
        or hashlib.sha256(content).hexdigest() != sha256
    ):
        return None
    return Picture(sha256, found, content)


class HagentOutputImage(HagentOutputEntity, ImageEntity):
    """An image of an agent. The state is the time of the image."""

    item_platform = "image"
    platform_attributes = frozenset({"access_token"})

    def __init__(self, runtime: HagentRuntime, agent_id: str, key: str) -> None:
        super().__init__(runtime, agent_id, key)
        # The base class of the outputs does not call the class of HA, which
        # makes the access tokens.
        ImageEntity.__init__(self, runtime.hass)
        self._picture: Picture | None = None
        self._fetch = asyncio.Lock()

    @property
    def _sha256(self) -> str | None:
        """The hash of the newest image."""
        value = self.output_value
        found = value.get("sha256") if isinstance(value, dict) else None
        return found if isinstance(found, str) and _HASH.fullmatch(found) else None

    @property
    def image_last_updated(self) -> datetime | None:
        """The time of the newest image."""
        if self._sha256 is None:
            return None
        return parse_datetime(self.option("value_at"))

    @property
    def content_type(self) -> str:
        """The type of the bytes that ``async_image`` gave last. HA reads it
        directly after the bytes."""
        return DEFAULT_TYPE if self._picture is None else self._picture.content_type

    async def async_image(self) -> bytes | None:
        """The bytes of the newest image, or ``None``. HA then shows an
        error, and it asks again after the next state."""
        async with self._fetch:
            sha256 = self._sha256
            if sha256 is None:
                return None
            if self._picture is None or self._picture.sha256 != sha256:
                try:
                    data = await self.runtime.output_image(
                        self.agent_id, self.key, sha256
                    )
                except LinkError:
                    return None
                picture = await self.hass.async_add_executor_job(
                    read_picture, data, sha256
                )
                if picture is None:
                    return None
                self._picture = picture
            return self._picture.content

    def _after_write(self) -> None:
        """Free the bytes of an image that is not the newest one."""
        super()._after_write()
        if self._picture is not None and self._picture.sha256 != self._sha256:
            self._picture = None
