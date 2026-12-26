"""A fake hagent for the boot test. It runs inside the machine, with the Python
of the agent, and serves the fakes of agentd/tests on the addresses of hagent.

It puts one chat message into the inbox and writes the chat to a file."""

from __future__ import annotations

import json
import os
import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import httpx2
from fake_channel import FakeChannel
from fake_provider import Provider

SOCKET = "/hagent/ipc/hagent.sock"
RESULT = Path("/run/fake-hagent.json")
channel = FakeChannel()
provider = Provider()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _serve(self) -> None:
        body = self.rfile.read(int(self.headers.get("content-length") or 0))
        request = httpx2.Request(
            self.command,
            f"http://hagent{self.path}",
            content=body,
            headers=dict(self.headers.items()),
        )
        fake = provider if self.path.startswith("/llm/") else channel
        answer = fake.handle(request)
        data = answer.content
        self.send_response(answer.status_code)
        self.send_header("content-type", answer.headers["content-type"])
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PATCH = do_PUT = _serve  # noqa: N815 - the names of the base class

    def log_message(self, *_: object) -> None: ...

    def address_string(self) -> str:
        return "agent"


class Tcp(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class Unix(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


Path(SOCKET).unlink(missing_ok=True)
for server in (Unix(SOCKET, Handler), Tcp(("127.0.0.1", 3180), Handler)):
    threading.Thread(target=server.serve_forever, daemon=True).start()
item = channel.put("message", {"text": "What is the temperature?"})
while True:
    found = {
        "item": channel.state(item),
        "messages": list(channel.messages.values()),
        "models": len(provider.bodies("/llm/openai/v1/responses")),
    }
    new = RESULT.with_suffix(".new")
    new.write_text(json.dumps(found))
    os.replace(new, RESULT)  # noqa: PTH105 - an atomic rename
    time.sleep(0.2)
