"""TASK-208.3: ``GET api/harnesses`` lists the harness descriptors."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hagent_app.agents.api import descriptor_json
from hagent_app.agents.definition import AgentDefinition
from hagent_app.harness.descriptor import DESCRIPTORS, HarnessDescriptor
from test_agents_api import Api, api  # noqa: F401 - the fixture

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
    assert data["default_kind"] == "code"
    by_kind = {h["kind"]: h for h in data["harnesses"]}
    assert list(by_kind) == list(DESCRIPTORS.kinds())
    code, pipeline = by_kind["code"], by_kind["pipeline"]
    assert code["definition_fields"] == [
        "library_skills",
        "models.jobs",
        "operator_instructions",
    ]
    assert code["other_fields"] == ["models.summary"]
    assert pipeline["definition_fields"] == ["models.summary"]
    assert "conversation" in code["features"]
    assert code["tabs"] == ["repository"]
    assert pipeline["tabs"][0] == "pipeline"
    assert code["available"] is True
    assert code["unavailable_reason"] is None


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
    assert data["default_kind"] == "code"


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
    route without the schemas (the UI does not read them)."""
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert data == {
        "default_kind": DESCRIPTORS.default_kind(),
        "harnesses": [_without_schema(descriptor_json(d)) for d in DESCRIPTORS],
    }
