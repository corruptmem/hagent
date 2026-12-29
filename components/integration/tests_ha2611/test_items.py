"""The shared tests of the managed inputs and outputs on HA Core 2026.11.1
(TASK-272). ``tests/world.py`` gives the reason for this file."""

from __future__ import annotations

import pytest
from custom_components.hagent.runtime import HagentRuntime
from homeassistant.core import HomeAssistant
from tests.test_items_climate_fan import *  # noqa: F403
from tests.test_items_dates import *  # noqa: F403
from tests.test_items_event import *  # noqa: F403
from tests.test_items_image import *  # noqa: F403
from tests.test_items_light import *  # noqa: F403
from tests.test_items_options import *  # noqa: F403
from tests.test_items_reconnect import *  # noqa: F403
from tests.test_items_todo import *  # noqa: F403
from tests.test_items_tracker import *  # noqa: F403
from tests.test_items_units import *  # noqa: F403

from .harness import DirectWorld, start
from .test_devices import hass, runtime  # noqa: F401 - fixtures


@pytest.fixture
async def world(hass: HomeAssistant, runtime: HagentRuntime) -> DirectWorld:  # noqa: F811
    return await start(hass, runtime)
