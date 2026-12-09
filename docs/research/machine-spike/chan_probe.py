"""Probe the channel from inside a machine: GET, a 1 MiB POST, and SSE timing."""

import json
import socket
import sys
import time

PATH = sys.argv[1] if len(sys.argv) > 1 else "/run/hagent/hagent.sock"


def request(raw: bytes) -> bytes:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(PATH)
    s.sendall(raw)
    out = b""
    while chunk := s.recv(65536):
        out += chunk
    return out


r = request(b"GET /hello HTTP/1.1\r\nHost: h\r\nConnection: close\r\n\r\n")
print("GET", r.split(b"\r\n\r\n", 1)[1].decode())
body = b"x" * (1 << 20)
t0 = time.time()
r = request(
    b"POST /echo HTTP/1.1\r\nHost: h\r\nConnection: close\r\nContent-Length: %d\r\n\r\n"
    % len(body)
    + body
)
print(
    "POST", r.split(b"\r\n\r\n", 1)[1].decode(), f"{(time.time() - t0) * 1000:.0f} ms"
)
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect(PATH)
s.sendall(b"GET /sse HTTP/1.1\r\nHost: h\r\n\r\n")
t0 = time.time()
buf = b""
while chunk := s.recv(4096):
    buf += chunk
    while b"\n\n" in buf:
        ev, buf = buf.split(b"\n\n", 1)
        line = ev.decode().splitlines()[-1]
        if line.startswith("data:"):
            print(f"SSE +{time.time() - t0:.2f}s n={json.loads(line[5:])['n']}")
