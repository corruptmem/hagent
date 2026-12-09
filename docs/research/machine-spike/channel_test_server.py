"""Test channel server on a UNIX socket (spike only, not production).

GET /hello -> JSON. GET /sse -> 5 server-sent events, 0.5 s apart.
POST /echo -> echoes the body (machine-to-host stream direction).
"""

import json
import socketserver
import sys
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        if self.path == "/sse":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            for i in range(5):
                self.wfile.write(
                    f"data: {json.dumps({'n': i, 't': time.time()})}\n\n".encode()
                )
                self.wfile.flush()
                time.sleep(0.5)
            self.close_connection = True
            return
        body = json.dumps({"path": self.path, "server": "host"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length", "0"))
        data = self.rfile.read(n)
        body = json.dumps({"received_bytes": len(data)}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def get_request(self):  # type: ignore[no-untyped-def]
        req, _ = super().get_request()
        return req, ("unix", 0)


if __name__ == "__main__":
    path = Path(sys.argv[1])
    path.unlink(missing_ok=True)
    with Server(str(path), Handler) as srv:
        path.chmod(0o660)
        srv.serve_forever()
