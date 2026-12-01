"""Non-finite numbers (``NaN``, ``Infinity``, ``-Infinity``) never run and
never reach a store or an API response (task-67).

JSON has no such numbers. The parsers of Python and pydantic keep them, so
the app refuses them at each entry: the tool executor, the rule store, the
invocation request, the skill store and the HTTP API.
"""

from __future__ import annotations

import ast
import json
import math
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app import json_text
from hagent_app.http import HttpServer, json_response, read_json
from hagent_app.router.models import InvocationRequest
from hagent_app.rules.store import RuleStore
from hagent_app.skills.format import extra_json, parse_skill
from hagent_app.skills.service import SkillLibrary
from hagent_app.tools import ToolContext
from hagent_app.tools.executor import ToolExecutor
from hagent_app.tools.stores import StoreError
from helpers.tools import Harness, harness

SRC = Path(__file__).resolve().parents[1] / "src" / "hagent_app"
NON_FINITE = [math.nan, math.inf, -math.inf]
CONTROL_KITCHEN = {"tools__ha": {"level": "control", "scope": {"areas": ["kitchen"]}}}


def _strict(text: str) -> Any:
    """Parse ``text`` as JSON. Fail on ``NaN`` and ``Infinity``."""

    def refuse(token: str) -> Any:
        msg = f"{token} in JSON text"
        raise AssertionError(msg)

    return json.loads(text, parse_constant=refuse)


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        yield value


# ------------------------------------------------------------ json_text


def test_has_non_finite_finds_each_number_at_any_depth() -> None:
    assert not json_text.has_non_finite({"a": [1, 2.5, None, "nan", True]})
    for number in NON_FINITE:
        assert json_text.has_non_finite(number)
        assert json_text.has_non_finite({"a": {"b": [1, (2, number)]}})


# ------------------------------------------------ AC 1, AC 2: the executor


def _executor_for(h: Harness, origin: str) -> ToolExecutor:
    """The executor of each origin, as the app wires it."""
    if origin == "code":
        return h.executor.for_code()
    if origin == "rule":
        # The rule stage (``rules/stage.py``) uses this copy.
        return h.executor.without_approval()
    return h.executor


@pytest.mark.parametrize("number", NON_FINITE, ids=["nan", "inf", "-inf"])
@pytest.mark.parametrize("origin", ["turn", "code", "rule"])
async def test_the_executor_refuses_a_non_finite_ha_call(
    h: Harness, origin: str, number: float
) -> None:
    agent = await h.agent(**CONTROL_KITCHEN)
    h.reset()
    ctx = ToolContext(
        agent, invocation_id="inv-1", origin="code" if origin == "code" else None
    )
    result = await _executor_for(h, origin).execute(
        ctx,
        "ha.call_service",
        {
            "domain": "light",
            "service": "turn_on",
            "target": {"entity_id": "light.kitchen"},
            "data": {"brightness_pct": number},
        },
    )
    assert not result.ok
    assert result.error_code == "invalid_arguments"
    assert "not finite" in (result.error or "")
    assert h.ha.ha_commands() == []
    assert h.store_calls() == []
    # One audit row for the refusal. It holds valid JSON (null).
    [entry] = await h.audit.entries(agent.id)
    assert entry.decision == "denied"
    assert entry.reason_code == "invalid_arguments"
    assert entry.request is not None
    assert entry.request["data"] == {"brightness_pct": None}


@pytest.mark.parametrize("origin", ["turn", "rule"])
async def test_the_executor_refuses_a_non_finite_store_write(
    h: Harness, origin: str
) -> None:
    agent = await h.agent(tools__self=True, **CONTROL_KITCHEN)
    h.reset()
    ctx = ToolContext(agent, invocation_id="inv-1")
    result = await _executor_for(h, origin).execute(
        ctx,
        "self.create",
        {
            "kind": "rule",
            "spec": {
                "trigger": {"entity_id": "light.kitchen", "above": math.inf},
                "action": {"service": "light.turn_on"},
            },
        },
    )
    assert result.error_code == "invalid_arguments"
    assert "not finite" in (result.error or "")
    assert h.store_calls() == []
    assert len(await h.audit.entries(agent.id)) == 1


async def test_the_code_executor_refuses_a_non_finite_knowledge_write(
    h: Harness,
) -> None:
    agent = await h.agent()
    h.reset()
    ctx = ToolContext(agent, invocation_id="inv-1", origin="code")
    result = await h.executor.for_code().execute(
        ctx,
        "knowledge.write",
        {"store_id": "x", "path": "a.md", "mode": "create", "content": math.nan},
    )
    assert result.error_code == "invalid_arguments"
    assert "not finite" in (result.error or "")
    assert h.store_calls() == []
    [entry] = await h.audit.entries(agent.id)
    assert entry.decision == "denied"


# ----------------------------------------------------- AC 3: the stores


async def test_the_rule_store_refuses_a_non_finite_spec(h: Harness) -> None:
    agent = await h.agent()
    store = RuleStore()
    store.bind(h.db)
    bad = {"trigger": {"entity_id": "light.kitchen", "above": math.nan}}
    good = {"trigger": {"entity_id": "light.kitchen", "above": 1.5}}

    with pytest.raises(StoreError) as err:
        await store.create(agent.id, "rule", bad)
    assert err.value.code == "invalid_spec"
    assert await store.list_items(agent.id, "rule") == []

    created = await store.create(agent.id, "rule", good)
    rule_id = created["id"]
    with pytest.raises(StoreError):
        await store.update(agent.id, "rule", rule_id, bad)
    with pytest.raises(StoreError):
        await store.apply_changes(agent.id, [{"op": "add", "spec": bad}], reason="add")
    with pytest.raises(StoreError):
        await store.apply_changes(
            agent.id,
            [{"op": "edit", "handler_id": rule_id, "spec": bad}],
            reason="edit",
        )
    # The store holds version 1 of the good spec only.
    [item] = await store.list_items(agent.id, "rule")
    assert item["id"] == rule_id
    rows = await h.db.run(
        lambda c: c.execute("SELECT spec FROM rule_versions").fetchall()
    )
    assert [_strict(r[0]) for r in rows] == [good]


@pytest.mark.parametrize("number", NON_FINITE, ids=["nan", "inf", "-inf"])
def test_an_invocation_request_refuses_non_finite_data(number: float) -> None:
    with pytest.raises(ValueError, match="not finite"):
        InvocationRequest("a" * 32, "invoke", data={"level": [1, number]})
    with pytest.raises(ValueError, match="not finite"):
        InvocationRequest(
            "a" * 32, "invoke", result_schema={"type": "number", "maximum": number}
        )


def test_the_queue_row_of_a_request_is_valid_json() -> None:
    # The app writes the caller metadata. A non-finite number there becomes
    # null, so the queue row stays valid JSON.
    request = InvocationRequest(
        "a" * 32, "event", data={"x": 1.5}, caller={"value": math.inf}
    )
    raw = _strict(request.to_json())
    assert raw["caller"] == {"value": None}
    assert raw["data"] == {"x": 1.5}


async def test_skill_files_hold_no_non_finite_number(h: Harness) -> None:
    text = (
        "---\nname: ops\ndescription: Ops.\nlicense: .nan\n"
        "compatibility: .inf\nmetadata:\n  level: -.inf\n---\n\nSteps.\n"
    )
    doc = parse_skill(text, {"notes.md": "x"})
    assert doc.extra["license"] == "nan"
    assert doc.extra["compatibility"] == "inf"
    assert doc.extra["metadata"] == {"level": "-inf"}
    _strict(extra_json(doc))

    await SkillLibrary(h.db).create(text, {"notes.md": "x"})
    rows = await h.db.run(
        lambda c: c.execute("SELECT files, extra FROM skill_versions").fetchall()
    )
    for files, extra in rows:
        _strict(files)
        assert not json_text.has_non_finite(_strict(extra))


# ------------------------------------------------------- AC 4: the API


def test_no_route_calls_web_json_response() -> None:
    """Each route uses ``http.json_response``. Only that helper calls
    ``web.json_response``, with ``json_text.dumps``."""
    found: list[str] = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found.extend(
            str(path.relative_to(SRC))
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute)
            and node.attr == "json_response"
            and isinstance(node.value, ast.Name)
            and node.value.id == "web"
        )
    assert found == ["http/errors.py"]


def test_no_route_builds_a_json_response_by_hand() -> None:
    """No route returns ``web.Response(..., content_type="application/json")``.
    Such a response skips ``json_text.dumps`` and can hold NaN."""
    found: list[str] = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found.extend(
            str(path.relative_to(SRC))
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "Response"
            and any(
                kw.arg == "content_type"
                and isinstance(kw.value, ast.Constant)
                and kw.value.value == "application/json"
                for kw in node.keywords
            )
        )
    assert found == []


async def _client(handler: Any) -> TestClient[Any, Any]:
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes([web.post("/api/x", handler)])
    return TestClient(TestServer(http.make_app()))


async def test_json_response_writes_null_for_non_finite_numbers() -> None:
    async def handler(_request: web.Request) -> web.Response:
        return json_response({"a": math.nan, "b": [math.inf, -math.inf, 1.5]})

    async with await _client(handler) as client:
        resp = await client.post("/api/x", data=b"{}")
        assert resp.status == 200
        assert _strict(await resp.text()) == {"a": None, "b": [None, None, 1.5]}


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity"])
async def test_read_json_refuses_a_body_with_non_finite_tokens(token: str) -> None:
    async def handler(request: web.Request) -> web.Response:
        return json_response({"body": await read_json(request)})

    async with await _client(handler) as client:
        resp = await client.post("/api/x", data=f'{{"a": [1, {token}]}}'.encode())
        assert resp.status == 400
        body = _strict(await resp.text())
        assert body["error"]["code"] == "invalid_json"
