"""The limits of the scheduler, which a test can change.

The limits are constants of the app (TASK-255.4). A test that calls
``set_limits`` must use ``keep_limits`` in a fixture, which puts the values
back at the end of the test."""

from __future__ import annotations

from typing import Any

import pytest
from hagent_app.scheduler import component, specs

LIMITS = ("MIN_INTERVAL_SECONDS", "MAX_SCHEDULES", "DEBOUNCE_SECONDS")


def keep_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (specs, component):
        for name in LIMITS:
            monkeypatch.setattr(module, name, getattr(module, name))


def set_limits(changes: dict[str, Any]) -> None:
    """Take the keys ``scheduling__*`` out of ``changes`` and apply them."""
    for key in [k for k in changes if k.startswith("scheduling__")]:
        name = key.removeprefix("scheduling__").upper()
        assert name in LIMITS, name
        value = changes.pop(key)
        for module in (specs, component):
            setattr(module, name, value)
