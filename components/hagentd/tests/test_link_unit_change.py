"""A change of the unit on the link (TASK-279).

``docs/link-unit-change.json`` holds the outputs and the inputs of an agent
before and after a change of the unit. This test proves that the app sends
exactly these. The integration tests give the same file to HA
(``test_items_units.py``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from test_machine_chat import Env
from test_machine_inputs import _change, _put
from test_machine_inputs import env as env  # noqa: PLC0414 - the fixture

FIXTURE = Path(__file__).resolve().parents[3] / "docs" / "link-unit-change.json"
# The times and the context IDs differ on each run: the file holds these, in
# the order in which the app made the values.
TIMES = ("2026-01-01T08:00:00+00:00", "2026-01-01T09:00:00+00:00")
CONTEXTS = ("01JABCDEFGHJKMNPQRSTVWXYZ0", "01JABCDEFGHJKMNPQRSTVWXYZ1")
SPEC = {"name": "Water", "device_class": "temperature", "unit": "°C"}
OUTPUT = {**SPEC, "platform": "sensor"}
INPUT = {**SPEC, "platform": "number", "min": -100, "max": 200}


def _fixed(snapshots: dict[str, Any]) -> dict[str, Any]:
    """``snapshots`` with the values of the file for each time and context."""
    found: dict[str, dict[str, str]] = {"value_at": {}, "context_id": {}}
    for snapshot in snapshots.values():
        for item in (*snapshot["outputs"], *snapshot["inputs"]):
            for name, values in (("value_at", TIMES), ("context_id", CONTEXTS)):
                if item[name] is not None:
                    seen = found[name]
                    # Each output and input has its own values.
                    key = f"{item['key']} {item[name]}"
                    if key not in seen:
                        own = [k for k in seen if k.startswith(f"{item['key']} ")]
                        seen[key] = values[len(own)]
                    item[name] = seen[key]
    return snapshots


async def test_the_app_sends_the_snapshots_of_the_fixture(env: Env) -> None:
    agent = await env.machine_agent()

    assert env.machine.outputs is not None
    outputs = env.machine.outputs

    async def snapshot() -> dict[str, Any]:
        return {
            "outputs": await outputs.link_outputs(agent.id),
            "inputs": await env.inputs.link_inputs(agent.id),
        }

    await env.call(agent.id, "PUT", "/outputs/water", OUTPUT)
    await env.call(agent.id, "POST", "/outputs/water/value", {"value": 20})
    await _put(env, agent.id, "target", INPUT)
    await _change(env, agent.id, "target", 20)
    before = await snapshot()
    await env.call(agent.id, "PUT", "/outputs/water", {**OUTPUT, "unit": "°F"})
    await _put(env, agent.id, "target", {**INPUT, "unit": "°F"})

    expected = json.loads(FIXTURE.read_text())
    del expected["_comment"]
    assert _fixed({"before": before, "after": await snapshot()}) == expected
