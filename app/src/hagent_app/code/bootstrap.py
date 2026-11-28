"""The bootstrap of the worker of a code agent (design-code-first 9.2, 10.1).

The bootstrap runs in the sandbox with the CPython 3.14 of the sandbox root
(``python3.14 -I``). It uses the standard library only. The launcher copies
it into the private ``/tmp`` of the sandbox (bwrap ``--file``), so no file
of the tree runs because of its name.

It:

1. adds the site packages of the environment at ``/env`` and the folder
   ``/code/src`` of the run tree to ``sys.path``;
2. imports the entry function once. It sends ``ready``, or
   ``import_error`` with the traceback and stops;
3. waits for ``invoke`` frames and runs one invocation at a time. It sends
   ``result`` with the JSON form of the return value, or ``error`` with
   the exception.

Each frame is a 4-byte big-endian length, then UTF-8 JSON. The app reads
the length first and stops the worker when it passes 4 MiB. The bootstrap
sends a smaller frame in place of a result that is too large.

``sys.stdout`` and ``sys.stderr`` count the bytes that they write. Each
``result`` and ``error`` frame holds the counts, so the app knows how much
output to read before it closes the record of the invocation. Output that a
C library writes to the file descriptor directly is not in the count.
"""

from __future__ import annotations

from hagent_app.sandbox.launcher import CODE_MOUNT, ENV_MOUNT

ENV_SITE = f"{ENV_MOUNT}/lib/python3.14/site-packages"
CODE_SRC = f"{CODE_MOUNT}/src"
MAX_FRAME = 4 * 1024 * 1024
FILE_NAME = "worker.py"

BOOTSTRAP_CODE = f"""\
import asyncio, importlib, inspect, io, json, os, site, struct, sys, traceback

MAX_FRAME = {MAX_FRAME}


class _Count(io.RawIOBase):
    def __init__(self, fd):
        self.fd = fd
        self.count = 0

    def writable(self):
        return True

    def write(self, data):
        written = os.write(self.fd, data)
        self.count += written
        return written


_out = _Count(1)
_err = _Count(2)
sys.stdout = io.TextIOWrapper(
    io.BufferedWriter(_out), encoding="utf-8", errors="backslashreplace",
    line_buffering=True,
)
sys.stderr = io.TextIOWrapper(
    io.BufferedWriter(_err), encoding="utf-8", errors="backslashreplace",
    line_buffering=True,
)


def _option(name):
    args = sys.argv[1:]
    return args[args.index(name) + 1]


_write_fd, _read_fd = (int(x) for x in _option("--channel").split(","))
_entry = _option("--entry")


def _send(obj):
    sys.stdout.flush()
    sys.stderr.flush()
    obj["stdout_bytes"] = _out.count
    obj["stderr_bytes"] = _err.count
    data = json.dumps(obj, ensure_ascii=False, allow_nan=False).encode()
    view = memoryview(struct.pack(">I", len(data)) + data)
    while view:
        view = view[os.write(_write_fd, view):]


def _read_exact(size):
    data = b""
    while len(data) < size:
        chunk = os.read(_read_fd, size - len(data))
        if not chunk:
            return None
        data += chunk
    return data


def _recv():
    head = _read_exact(4)
    if head is None:
        return None
    (size,) = struct.unpack(">I", head)
    if size > MAX_FRAME:
        return None
    body = _read_exact(size)
    return None if body is None else json.loads(body)


def _describe(err):
    frames = traceback.extract_tb(err.__traceback__)
    return {{
        "exc_type": type(err).__qualname__[:200],
        "message": str(err)[:4000],
        "traceback": "".join(traceback.format_exception(err))[-16000:],
        "frames": [[f.filename, f.name, f.lineno or 0] for f in frames][-50:],
    }}


def _plain(value):
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return dump(mode="json")
    return value


def _result(ident, value):
    kind = type(value).__qualname__[:200]
    try:
        plain = _plain(value)
        size = len(json.dumps(plain, ensure_ascii=False, allow_nan=False).encode())
    except Exception:
        return {{"type": "result", "id": ident, "value": None,
                "value_type": kind, "unserialisable": True}}
    if size > MAX_FRAME - 65536:
        return {{"type": "result", "id": ident, "value": None,
                "value_type": kind, "size": size}}
    return {{"type": "result", "id": ident, "value": plain, "value_type": kind}}


def main():
    if os.path.isdir({ENV_SITE!r}):
        site.addsitedir({ENV_SITE!r})
    sys.path.insert(0, {CODE_SRC!r})
    try:
        module_name, _, function_name = _entry.partition(":")
        function = getattr(importlib.import_module(module_name), function_name)
        if not callable(function):
            raise TypeError(_entry + " is not callable")
    except BaseException as err:
        _send({{"type": "import_error", **_describe(err)}})
        return 1
    _send({{"type": "ready"}})
    loop = asyncio.new_event_loop()
    while True:
        message = _recv()
        if message is None:
            return 0
        if message.get("type") != "invoke":
            continue
        ident = message.get("id")
        try:
            value = function(message.get("invocation"))
            if inspect.isawaitable(value):
                value = loop.run_until_complete(value)
        except BaseException as err:
            _send({{"type": "error", "id": ident, **_describe(err)}})
            continue
        _send(_result(ident, value))


sys.exit(main())
"""
