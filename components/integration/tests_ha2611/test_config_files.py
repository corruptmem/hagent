"""The real check of the config files on HA Core 2026.11.1 (TASK-300), and the loader of
this version. The other tests do not depend on the version."""

from __future__ import annotations

from tests.test_config_files import (  # noqa: F401
    files,
    folder,
    test_the_check_reads_the_changed_files,
    test_the_real_check,
)

from .test_devices import hass  # noqa: F401 - a fixture
