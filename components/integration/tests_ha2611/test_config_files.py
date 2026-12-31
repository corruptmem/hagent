"""The tests of the config files on HA Core 2026.11.1 (TASK-300). They run the
check of this HA version too."""

from __future__ import annotations

from tests.test_config_files import *  # noqa: F403

from .test_devices import hass  # noqa: F401 - a fixture
