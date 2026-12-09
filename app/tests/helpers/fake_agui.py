"""A fake agent endpoint of a machine (TASK-210.5).

It listens on a TCP port of the loopback, as an agent listens in its
machine. The fake Incus forwards the ``bind=host`` port device to it.

- ``POST /agui``: AG-UI 1.0. By default, Pydantic AI serves the run
  (``AGUIAdapter``) with a ``FunctionModel`` that echoes the user text. A
  test can set ``script`` to send its own events instead.
- ``POST /mcp``: a small MCP server over streamable HTTP (JSON answers):
  ``initialize``, ``tools/call`` and ``resources/read``.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.ui.ag_ui import AGUIAdapter

VIEW_URI = "ui://heating/graph"
VIEW_HTML = (
    "<!doctype html><html><body><p id='v'>Heating graph</p>"
    "<script>document.getElementById('v').textContent='ran'</script>"
    "</body></html>"
)

type Script = Callable[[dict[str, Any]], list[dict[str, Any]]]


def _last_text(messages: list[ModelMessage]) -> str:
    text = ""
    for message in messages:
        for part in getattr(message, "parts", []):
            if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                text = part.content
    return text


def _echo(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    del info
    return ModelResponse(parts=[TextPart(f"Echo: {_last_text(messages)}")])


async def _echo_stream(
    messages: list[ModelMessage], info: AgentInfo
) -> AsyncIterator[str]:
    del info
    yield "Echo: "
    yield _last_text(messages)


@dataclass
class FakeAgent:
    """The state of the fake endpoint."""

    port: int = 0
    inputs: list[dict[str, Any]] = field(default_factory=list)
    script: Script | None = None
    # The HTTP status of each AG-UI request (200 runs the stream).
    status: int = 200
    mcp_requests: list[dict[str, Any]] = field(default_factory=list)
    view_csp: dict[str, Any] | None = None


def run_events(
    body: dict[str, Any], *extra: dict[str, Any], finish: bool = True
) -> list[dict[str, Any]]:
    """A run of ``body`` with ``extra`` events between the start and the
    end."""
    thread, run = body["threadId"], body["runId"]
    events = [{"type": "RUN_STARTED", "threadId": thread, "runId": run}, *extra]
    if finish:
        events.append({"type": "RUN_FINISHED", "threadId": thread, "runId": run})
    return events


def text_events(message_id: str, text: str) -> list[dict[str, Any]]:
    return [
        {"type": "TEXT_MESSAGE_START", "messageId": message_id, "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "messageId": message_id, "delta": text},
        {"type": "TEXT_MESSAGE_END", "messageId": message_id},
    ]


def _app(fake: FakeAgent) -> web.Application:
    agent = Agent(FunctionModel(_echo, stream_function=_echo_stream))

    async def agui(request: web.Request) -> web.StreamResponse:
        raw = await request.read()
        body = json.loads(raw)
        fake.inputs.append(body)
        if fake.status != 200:
            return web.Response(status=fake.status, text="busy")
        response = web.StreamResponse(
            headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"}
        )
        await response.prepare(request)
        if fake.script is not None:
            for event in fake.script(body):
                await response.write(f"data: {json.dumps(event)}\n\n".encode())
            return response
        run_input = AGUIAdapter.build_run_input(raw)
        adapter = AGUIAdapter(agent, run_input, accept="text/event-stream")
        async for chunk in adapter.encode_stream(adapter.run_stream()):
            await response.write(chunk.encode())
        return response

    async def mcp(request: web.Request) -> web.Response:
        body = await request.json()
        fake.mcp_requests.append(body)
        method = body.get("method")
        ident = body.get("id")
        if ident is None:
            return web.Response(status=202)
        if method == "initialize":
            result: Any = {
                "protocolVersion": body["params"]["protocolVersion"],
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {"name": "fake", "version": "1"},
            }
            return web.json_response(
                {"jsonrpc": "2.0", "id": ident, "result": result},
                headers={"Mcp-Session-Id": "s1"},
            )
        if request.headers.get("Mcp-Session-Id") != "s1":
            return web.Response(status=400, text="no session")
        if method == "tools/call":
            name = body["params"]["name"]
            result = {
                "content": [{"type": "text", "text": f"called {name}"}],
                "structuredContent": {"tool": name},
            }
        elif method == "resources/read":
            meta: dict[str, Any] = {}
            if fake.view_csp is not None:
                meta = {"ui": {"csp": fake.view_csp}}
            result = {
                "contents": [
                    {
                        "uri": body["params"]["uri"],
                        "mimeType": "text/html;profile=mcp-app",
                        "text": VIEW_HTML,
                        "_meta": meta,
                    }
                ]
            }
        else:
            return web.json_response(
                {
                    "jsonrpc": "2.0",
                    "id": ident,
                    "error": {"code": -32601, "message": "no such method"},
                }
            )
        return web.json_response({"jsonrpc": "2.0", "id": ident, "result": result})

    app = web.Application()
    app.router.add_post("/agui", agui)
    app.router.add_post("/mcp", mcp)
    return app


@asynccontextmanager
async def fake_agui() -> AsyncIterator[FakeAgent]:
    """Run the fake endpoint on a free port of the loopback."""
    fake = FakeAgent()
    runner = web.AppRunner(_app(fake), access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    server = site._server
    assert server is not None
    fake.port = server.sockets[0].getsockname()[1]  # type: ignore[attr-defined]
    try:
        yield fake
    finally:
        await runner.cleanup()
