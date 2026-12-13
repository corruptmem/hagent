"""TASK-208.3: ``GET api/harnesses`` lists the harness descriptors."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from hagent_app.agents.api import descriptor_json
from hagent_app.agents.definition import AgentDefinition
from hagent_app.config import SUPERVISOR_WS_URL, Config
from hagent_app.harness.descriptor import (
    CHECK_FAILED,
    DESCRIPTORS,
    RESTART_NEEDED,
    DescriptorRegistry,
    HarnessDescriptor,
)
from hagent_app.harness.kinds import MACHINE_SHOWN_FIELDS
from test_agents_api import Api, api  # noqa: F401 - the fixture

# The configuration of an HA app install (no machines).
SUPERVISOR_CONFIG = Config(
    ha_url=SUPERVISOR_WS_URL,
    ha_token="unused",  # noqa: S106
    data_dir=Path("/nonexistent"),
)

FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "frontend"
    / "src"
    / "test"
    / "fixtures"
    / "harnesses.json"
)


async def test_the_route_lists_each_harness(api: Api) -> None:  # noqa: F811
    status, data = await api.call("GET", "/api/harnesses")
    assert status == 200
    # The machine harness has the lowest order (TASK-210.3). The UI falls
    # back to code when it is unavailable.
    assert data["default_kind"] == "machine"
    by_kind = {h["kind"]: h for h in data["harnesses"]}
    assert list(by_kind) == list(DESCRIPTORS.kinds())
    code, pipeline = by_kind["code"], by_kind["pipeline"]
    assert code["definition_fields"] == [
        "library_skills",
        "models.jobs",
        "operator_instructions",
        "remote",
        "trajectory_judge.enabled",
    ]
    # TASK-82.2: a code agent sets the runtime settings in agent.toml.
    runtime = [
        "concurrency",
        "models.cache_lifetime",
        "on_failure",
        "scheduling",
        "tool_results",
    ]
    assert code["other_fields"] == sorted(
        [
            "budget.max_tokens",
            "budget.max_tool_calls",
            "machine.egress",
            "machine.limits",
            "machine.notify_critical",
            "machine.repos",
            "models.summary",
            *runtime,
        ]
    )
    assert pipeline["definition_fields"] == sorted(
        ["budget.max_tokens", "budget.max_tool_calls", "models.summary", *runtime]
    )
    assert "conversation" in code["features"]
    assert code["tabs"] == ["repository"]
    assert pipeline["tabs"][0] == "pipeline"
    assert code["new_agent_order"] < pipeline["new_agent_order"]
    assert code["available"] is True
    assert code["unavailable_reason"] is None
    machine = by_kind["machine"]
    assert machine["new_agent_order"] < code["new_agent_order"]
    # The machine has no agent.toml: it keeps the runtime settings that the
    # router reads for it (TASK-210.13).
    assert machine["definition_fields"] == [
        "concurrency",
        "machine.egress",
        "machine.limits",
        "machine.notify_critical",
        "machine.repos",
        "on_failure",
        "operator_instructions",
    ]
    # TASK-210.13: only the machine has a whitelist of the definition view.
    assert machine["shown_fields"] == list(MACHINE_SHOWN_FIELDS)
    assert machine["hidden_fields"] == []
    assert code["shown_fields"] is None
    assert pipeline["shown_fields"] is None
    assert "conversation" not in machine["features"]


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
    assert by_kind["code"]["available"] is True
    # The default harness does not change: the UI falls back.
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


async def test_check_again_refuses_an_unknown_kind_and_a_harness_with_no_check(
    api: Api,  # noqa: F811
) -> None:
    status, data = await api.call("POST", "/api/harnesses/nothing/check")
    assert (status, data["error"]["code"]) == (404, "not_found")
    status, data = await api.call("POST", "/api/harnesses/code/check")
    assert (status, data["error"]["code"]) == (400, "bad_request")


def test_a_passing_check_with_no_runtime_needs_a_restart() -> None:
    """Only a start binds a runtime. A check that passes later keeps the
    harness unavailable until the restart, so the router never takes work
    that it has no runtime for."""
    registry = DescriptorRegistry()
    registry.register(
        HarnessDescriptor(kind="late", title="L", prerequisite=lambda _c: None)
    )
    registry.mark_unavailable("late", "incus_unreachable: The API failed.")
    reason = registry.recheck("late", None)
    assert reason is None
    assert registry.record("late", reason, runs=False) == RESTART_NEEDED
    assert registry.unavailable_reason("late") == RESTART_NEEDED
    assert registry.record("late", reason, runs=True) is None
    assert registry.unavailable_reason("late") is None


def test_check_again_touches_only_its_own_harness() -> None:
    def broken(_config: object) -> str | None:
        raise RuntimeError

    registry = DescriptorRegistry()
    registry.register(HarnessDescriptor(kind="broken", title="B", prerequisite=broken))
    registry.register(
        HarnessDescriptor(kind="other", title="O", prerequisite=lambda _c: None)
    )
    registry.mark_unavailable("other", "incus_unreachable: The API failed.")
    reason = registry.recheck("broken", None)
    assert reason == CHECK_FAILED
    registry.record("broken", reason, runs=True)
    assert registry.unavailable_reason("broken") == CHECK_FAILED
    # The mark of the other harness stays (``check`` would clear it).
    assert registry.unavailable_reason("other") == "incus_unreachable: The API failed."


def test_the_default_kind_has_the_lowest_order() -> None:
    registry = DescriptorRegistry()
    registry.register(HarnessDescriptor(kind="a", title="A", new_agent_order=2))
    registry.register(HarnessDescriptor(kind="b", title="B", new_agent_order=1))
    registry.register(HarnessDescriptor(kind="c", title="C", new_agent_order=1))
    # A tie goes to the first registered. The registration order stays.
    assert registry.default_kind() == "b"
    assert registry.kinds() == ("a", "b", "c")
    assert DescriptorRegistry().default_kind() is None


async def test_each_kind_has_its_own_schema(api: Api) -> None:  # noqa: F811
    _, data = await api.call("GET", "/api/harnesses")
    by_kind = {h["kind"]: h["schema"] for h in data["harnesses"]}
    code, pipeline = by_kind["code"], by_kind["pipeline"]
    assert code["properties"]["kind"]["const"] == "code"
    assert "operator_instructions" in code["properties"]
    assert "operator_instructions" not in pipeline["properties"]
    assert "jobs" in code["$defs"]["Models"]["properties"]
    assert "summary" not in code["$defs"]["Models"]["properties"]
    assert "summary" in pipeline["$defs"]["Models"]["properties"]
    assert "jobs" not in pipeline["$defs"]["Models"]["properties"]
    # The common schema route stays the same.
    _, schema = await api.call("GET", "/api/agents/schema")
    assert schema == AgentDefinition.model_json_schema(by_alias=True, mode="validation")


def _without_schema(item: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in item.items() if k != "schema"}


def test_frontend_harnesses_fixture_matches_the_api() -> None:
    """The front-end fake API serves this fixture. It is the body of the
    route without the schemas (the UI does not read them). The check runs
    for an HA app install, so the machine harness is unavailable."""
    DESCRIPTORS.check(SUPERVISOR_CONFIG)
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert data == {
        "default_kind": DESCRIPTORS.default_kind(),
        "harnesses": [_without_schema(descriptor_json(d)) for d in DESCRIPTORS],
    }
