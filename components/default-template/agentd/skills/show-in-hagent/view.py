"""An MCP server for the views in my chat messages. Change TOOLS, call and the page."""

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

PAGE = Path(__file__).with_name("view.html")
URI = "ui://views/graph"
# A tool that only the page calls gets "visibility": ["app"] in "ui".
TOOLS = [
    {
        "name": "graph",
        "description": "Show points in 3D. Input: points, a list of [x, y, z].",
        "inputSchema": {"type": "object"},
        "_meta": {"ui": {"resourceUri": URI}},
    }
]


def call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Only read here: hagent calls the tool at each post, and the page can call it."""
    points = args["points"]
    return {
        "content": [{"type": "text", "text": f"{name}: {len(points)} points"}],
        "structuredContent": {"points": points},
    }


def answer(method: str, params: dict[str, Any]) -> dict[str, Any]:
    if method == "initialize":
        return {
            "protocolVersion": params["protocolVersion"],
            "serverInfo": {"name": "views", "version": "1"},
            "capabilities": {"tools": {}, "resources": {}},
        }
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        return call(params["name"], params.get("arguments") or {})
    if method == "resources/read":
        page = {"uri": URI, "mimeType": "text/html;profile=mcp-app"}
        return {"contents": [{**page, "text": PAGE.read_text()}]}
    raise ValueError(method)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        out = {"jsonrpc": "2.0", "id": body.get("id")}
        try:
            if "id" in body:
                out["result"] = answer(body["method"], body.get("params") or {})
        except Exception as err:
            out["error"] = {"code": -32000, "message": repr(err)}
        data = json.dumps(out).encode() if "id" in body else b""
        self.send_response(200 if data else 202)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
