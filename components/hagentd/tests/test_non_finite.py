"""Non-finite numbers (``NaN``, ``Infinity``, ``-Infinity``) never run and
never reach a store or an API response (task-67).

JSON has no such numbers. The parsers of Python and pydantic keep them, so
the app refuses them at each entry: the tool executor, the rule store, the
invocation request, the skill store and the HTTP API.
"""

from __future__ import annotations

import json
import math
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.http import HttpServer, json_response, read_json
from hagent_app.router.models import InvocationRequest
from hagent_app.tools import ToolContext
from helpers.tools import Harness, harness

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


# ------------------------------------------------ AC 1, AC 2: the executor


@pytest.mark.parametrize("number", NON_FINITE, ids=["nan", "inf", "-inf"])
@pytest.mark.parametrize("origin", ["turn", "code"])
async def test_the_executor_refuses_a_non_finite_ha_call(
    h: Harness, origin: str, number: float
) -> None:
    agent = await h.agent(**CONTROL_KITCHEN)
    h.reset()
    ctx = ToolContext(
        agent, invocation_id="inv-1", origin="code" if origin == "code" else None
    )
    result = await h.executor.execute(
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


# ----------------------------------------------------- AC 3: the stores


@pytest.mark.parametrize("number", NON_FINITE, ids=["nan", "inf", "-inf"])
def test_an_invocation_request_refuses_non_finite_data(number: float) -> None:
    with pytest.raises(ValueError, match="not finite"):
        InvocationRequest("a" * 32, "invoke", data={"level": [1, number]})
    with pytest.raises(ValueError, match="not finite"):
        InvocationRequest(
            "a" * 32, "invoke", result_schema={"type": "number", "maximum": number}
        )


# ------------------------------------------------------- AC 4: the API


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
