"""A fake MCP endpoint of a machine (TASK-210.5). TASK-210.16 removed
its AG-UI part.

It listens on a TCP port of the loopback, as an agent listens in its
machine. The fake Incus forwards the ``bind=host`` port device to it.

- ``POST /mcp``: a small MCP server over streamable HTTP (JSON answers):
  ``initialize``, ``tools/list``, ``tools/call`` and ``resources/read``. A page
  can call the tool ``refresh``. The tool ``secret`` is only for a model.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web

VIEW_URI = "ui://heating/graph"
VIEW_HTML = (
    "<!doctype html><html><body><p id='v'>Heating graph</p>"
    "<script>document.getElementById('v').textContent='ran'</script>"
    "</body></html>"
)


@dataclass
class FakeAgent:
    """The state of the fake endpoint."""

    port: int = 0
    mcp_requests: list[dict[str, Any]] = field(default_factory=list)
    view_csp: dict[str, Any] | None = None
    # The answer to ``tools/list`` in place of the good one.
    tools: Any = None


def _app(fake: FakeAgent) -> web.Application:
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
        if method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": "graph",
                        "inputSchema": {"type": "object"},
                        "_meta": {"ui": {"resourceUri": VIEW_URI}},
                    },
                    {"name": "refresh", "_meta": {"ui": {"visibility": ["app"]}}},
                    {"name": "secret", "_meta": {"ui": {"visibility": ["model"]}}},
                ]
            }
            if fake.tools is not None:
                result = {"tools": fake.tools}
        elif method == "tools/call":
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
    app.router.add_post("/mcp", mcp)
    return app


@asynccontextmanager
async def fake_mcp() -> AsyncIterator[FakeAgent]:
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
