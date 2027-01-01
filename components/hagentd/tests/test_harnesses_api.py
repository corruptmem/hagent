"""TASK-208.3: ``GET api/harnesses`` lists the harness descriptors."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from hagent_app.agents.api import descriptor_json
from hagent_app.harness.descriptor import (
    CHECK_FAILED,
    DESCRIPTORS,
    DescriptorRegistry,
    HarnessDescriptor,
)
from hagent_app.harness.kinds import MACHINE_SHOWN_FIELDS
from helpers.no_machines import NO_MACHINES
from test_agents_api import Api, api  # noqa: F401 - the fixture

FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "components"
    / "web"
    / "src"
    / "test"
    / "fixtures"
    / "harnesses.json"
)


async def test_the_route_lists_each_harness(api: Api) -> None:  # noqa: F811
    status, data = await api.call("GET", "/api/harnesses")
    assert status == 200
    assert data["default_kind"] == "machine"
    by_kind = {h["kind"]: h for h in data["harnesses"]}
    assert list(by_kind) == list(DESCRIPTORS.kinds())
    machine = by_kind["machine"]
    assert machine["definition_fields"] == [
        "machine.effort_caps",
        "machine.egress",
        "machine.egress_ends",
        "machine.egress_standard",
        "machine.limits",
        "machine.notify_critical",
        "machine.provider_tools",
        "machine.repos",
        "machine.template",
        "operator_instructions",
    ]
    # TASK-210.13: only the machine has a whitelist of the definition view.
    assert machine["shown_fields"] == list(MACHINE_SHOWN_FIELDS)
    assert machine["features"] == ["inbox", "pins"]
    assert machine["tabs"] == ["machine"]


async def test_the_route_reports_an_unavailable_harness(api: Api) -> None:  # noqa: F811
    reason = "Needs a standalone install with a machine runtime"
    fake = HarnessDescriptor(
        kind="fake", title="Fake", prerequisite=lambda _config: reason
    )
    DESCRIPTORS.register(fake)
    try:
        DESCRIPTORS.check(None)
        _, data = await api.call("GET", "/api/harnesses")
    finally:
        DESCRIPTORS.unregister(fake.kind)
        DESCRIPTORS.check(None)
    by_kind = {h["kind"]: h for h in data["harnesses"]}
    assert by_kind["fake"]["available"] is False
    assert by_kind["fake"]["unavailable_reason"] == reason
    assert by_kind["fake"]["schema"]["properties"]["kind"]["const"] == "fake"
    # The default harness does not change.
    assert data["default_kind"] == "machine"


def test_a_prerequisite_check_that_raises_marks_only_its_harness() -> None:
    def broken(_config: object) -> str | None:
        raise RuntimeError  # a probe of a missing sandbox host

    registry = DescriptorRegistry()
    registry.register(HarnessDescriptor(kind="broken", title="B", prerequisite=broken))
    registry.register(HarnessDescriptor(kind="fine", title="F"))
    registry.check(None)
    assert registry.unavailable_reason("broken") == CHECK_FAILED
    assert registry.unavailable_reason("fine") is None


async def test_check_again_runs_the_check_of_one_harness_in_a_thread(
    api: Api,  # noqa: F811
) -> None:
    """TASK-210.10 (#7): "check again" runs the check of the harness again,
    away from the event loop, and the route reports the new result."""
    reasons: list[str | None] = ["incus_access: No Incus socket."]
    threads: list[threading.Thread] = []

    def check(_config: object) -> str | None:
        threads.append(threading.current_thread())
        return reasons[-1]

    fake = HarnessDescriptor(kind="fake", title="Fake", prerequisite=check)
    DESCRIPTORS.register(fake)
    try:
        DESCRIPTORS.check(None)
        reasons.append(None)
        status, data = await api.call("POST", "/api/harnesses/fake/check")
        assert status == 200, data
        assert data["kind"] == "fake"
        assert (data["available"], data["unavailable_reason"]) == (True, None)
        assert threads[-1] is not threading.main_thread()
        # The next check fails: the harness is unavailable again.
        reasons.append("incus_access: The socket does not answer.")
        status, data = await api.call("POST", "/api/harnesses/fake/check")
        assert status == 200
        assert data["available"] is False
        assert data["unavailable_reason"] == reasons[-1]
        _, listed = await api.call("GET", "/api/harnesses")
        by_kind = {h["kind"]: h for h in listed["harnesses"]}
        assert by_kind["fake"]["unavailable_reason"] == reasons[-1]
    finally:
        DESCRIPTORS.unregister(fake.kind)
        DESCRIPTORS.check(None)


def _without_schema(item: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in item.items() if k != "schema"}


def test_frontend_harnesses_fixture_matches_the_api() -> None:
    """The front-end fake API serves this fixture. It is the body of the
    route without the schemas (the UI does not read them). The check runs
    for a host without Incus, so the machine harness is unavailable."""
    DESCRIPTORS.check(NO_MACHINES)
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert data == {
        "default_kind": DESCRIPTORS.default_kind(),
        "harnesses": [_without_schema(descriptor_json(d)) for d in DESCRIPTORS],
    }
