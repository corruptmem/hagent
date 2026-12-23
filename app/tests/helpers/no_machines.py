"""A configuration of a host that cannot run machines.

``DESCRIPTORS.check(NO_MACHINES)`` makes the machine harness unavailable: the
Incus socket does not exist. A test that made the harness available runs
this check at its end, so that the next test starts from the same state.
"""

from __future__ import annotations

from pathlib import Path

from hagent_app.config import Config

NO_MACHINES = Config(
    ha_url="ws://ha.invalid/api/websocket",
    ha_token="unused",  # noqa: S106 - a test value
    data_dir=Path("/nonexistent"),
    options={"machine": {"incus_socket": "/nonexistent/incus.sock"}},
)
