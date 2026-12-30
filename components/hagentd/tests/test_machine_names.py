"""Each name from a machine passes its check as a whole (TASK-292.33).

``$`` in a regular expression also matches before a newline at the end. So these
checks must compare the full text.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from hagent_app.machine import a2a, allowlist, output_routes, versions
from hagent_app.machine.allowlist import SNAPSHOT_NAME, is_port_device
from hagent_app.machine.config import SAFE_PATH
from hagent_app.machine.ports import PortError, clean_path, parse
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture

VERSION = "agent-20261230t184806z-7up6yd"


def _parses(name: str) -> bool:
    try:
        parse(name, {"port": 8080, "mode": "ui"})
    except PortError:
        return False
    return True


CHECKS: dict[str, tuple[Callable[[str], Any], str]] = {
    "port name": (_parses, "web"),
    "port path": (clean_path, "/a/b"),
    "port device": (is_port_device, "hagent-port-ui-web"),
    "version": (SNAPSHOT_NAME.fullmatch, VERSION),
    "version reason": (versions.reason_of, VERSION),
    "broken version": (
        lambda v: allowlist.broken_snapshot({"source": f"/x/{v}/rootfs"}),
        VERSION,
    ),
    "agent ID": (lambda v: _key(allowlist.AGENT_KEY, v), "0123"),
    "number": (lambda v: _key("limits.processes", v), "500"),
    "host path": (SAFE_PATH.fullmatch, "/var/lib"),
    "output key": (output_routes._KEY.fullmatch, "level"),
    "task": (lambda v: a2a._operation("GET", v), "tasks/t1"),
}


def _key(key: str, value: str) -> bool:
    unused: Any = None
    return allowlist.CONFIG_KEYS[key](value, unused, unused)


@pytest.mark.parametrize("what", CHECKS)
def test_a_newline_at_the_end_is_no_part_of_a_name(what: str) -> None:
    check, name = CHECKS[what]
    assert check(name)
    for wrong in (f"{name}\n", f"\n{name}", f"{name}\n\n"):
        assert not check(wrong), repr(wrong)


async def test_a_port_with_a_newline_in_its_name_opens_nothing(env: Env) -> None:
    agent = await env.machine_agent()
    before = len(env.fake.writes())
    for name in ("web%0A", "%0Aweb"):
        status, found = await env.call(
            agent.id, "PUT", f"/ports/{name}", {"port": 8080, "mode": "ui"}
        )
        assert (status, found["error"]["code"]) == (400, "bad_request"), found
    assert len(env.fake.writes()) == before
    assert await env.db("SELECT * FROM machine_ports") == []
