"""Spike task-66.1: the worker bootstrap. It runs inside the sandbox.

The host passes this file with bwrap ``--file``. The worker:

1. reads frames from fd 4 (app to worker) and writes frames to fd 3
   (worker to app). A frame is a 4-byte big-endian length, then UTF-8 JSON;
2. probes the sandbox once (open fds, network, memfd_create);
3. imports the modules in argv[1] (comma list), then the entry module
   ``agent`` from /code;
4. answers ``invoke`` messages until fd 4 closes.

Standard library only, so it runs on each interpreter.
"""

import importlib
import json
import os
import socket
import struct
import sys
import time
from pathlib import Path

T0 = time.perf_counter()
IN_FD, OUT_FD = 4, 3
MAX_FRAME = 4 * 1024 * 1024
S_IFIFO = 0o010000


def read_exact(n):
    buf = bytearray()
    while len(buf) < n:
        chunk = os.read(IN_FD, n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


def recv():
    head = read_exact(4)
    if head is None:
        return None
    (size,) = struct.unpack(">I", head)
    if size > MAX_FRAME:
        msg = "frame too large"
        raise ValueError(msg)
    body = read_exact(size)
    return None if body is None else json.loads(body)


def send(obj):
    body = json.dumps(obj, separators=(",", ":")).encode()
    data = struct.pack(">I", len(body)) + body
    view = memoryview(data)
    while view:
        view = view[os.write(OUT_FD, view) :]


def probe():
    """What the sandbox allows. The filter must refuse each network call."""
    out = {"fds": {}}
    for fd in range(64):
        try:
            st = os.fstat(fd)
        except OSError:
            continue
        kind = "fifo" if (st.st_mode & 0o170000) == S_IFIFO else oct(st.st_mode)
        out["fds"][fd] = kind
    try:
        socket.socket(socket.AF_INET, socket.SOCK_STREAM).close()
        out["af_inet"] = "allowed"
    except OSError as err:
        out["af_inet"] = f"refused: {err.strerror}"
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.connect("/tmp/none")  # noqa: S108 - a path that does not exist
            out["unix_connect"] = "allowed"
        except OSError as err:
            out["unix_connect"] = f"refused: {err.strerror}"
        finally:
            s.close()
    except OSError as err:
        out["unix_connect"] = f"socket refused: {err.strerror}"
    try:
        fd = os.memfd_create("x")
        os.close(fd)
        out["memfd_create"] = "allowed"
    except AttributeError:
        out["memfd_create"] = "not in this build"
    except OSError as err:
        out["memfd_create"] = f"refused: {err.strerror}"
    out["proc"] = Path("/proc/self").exists()
    out["python"] = sys.version.split()[0]
    out["pid_in_sandbox"] = os.getpid()
    return out


class Channel:
    """What the client library would offer: a tool call to the app."""

    def __init__(self):
        self.seq = 0

    def call(self, tool, **args):
        self.seq += 1
        send({"type": "call", "seq": self.seq, "tool": tool, "args": args})
        msg = recv()
        if msg is None or msg.get("type") != "call_result":
            msg = "channel closed"
            raise RuntimeError(msg)
        return msg.get("value")


def main():
    preload = [m for m in (sys.argv[1] if len(sys.argv) > 1 else "").split(",") if m]
    info = probe()
    sys.path[:0] = ["/code", "/env"]
    t_import = time.perf_counter()
    for name in preload:
        importlib.import_module(name)
    agent = importlib.import_module("agent")
    agent.CHANNEL = Channel()
    info["import_seconds"] = time.perf_counter() - t_import
    info["bootstrap_seconds"] = time.perf_counter() - T0
    send({"type": "ready", "info": info})
    while True:
        msg = recv()
        if msg is None:
            return
        if msg["type"] != "invoke":
            continue
        c0 = time.process_time_ns()
        try:
            result = agent.handle(msg["invocation"])
            reply = {"type": "result", "id": msg["id"], "result": result}
        except BaseException as err:
            reply = {
                "type": "error",
                "id": msg["id"],
                "exc": type(err).__name__,
                "message": str(err)[:500],
            }
        reply["cpu_self_ns"] = time.process_time_ns() - c0
        send(reply)


main()
