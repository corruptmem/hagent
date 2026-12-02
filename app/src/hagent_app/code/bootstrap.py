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
   With ``--invocation typed`` (``invocation = "typed"`` in ``agent.toml``)
   it also imports ``hagent.types`` and passes the typed invocation;
   otherwise it passes the plain JSON object;
3. waits for ``invoke`` frames and runs one invocation at a time. It sends
   ``result`` with the JSON form of the return value, or ``error`` with
   the exception.

The bootstrap owns the channel. It gives the client library one function,
``call(tool, args)``, in the module ``_hagent_channel`` (TASK-66.5). The
function sends a ``call`` frame and waits for its ``call_result``. A lock
keeps one call on the channel at a time, also with threads. A flag marks the
active invocation. The main loop clears the flag and sends the ``result`` or
``error`` frame under the same lock. So a call from a thread never reads the
next ``invoke`` frame, and a call after the return gets ``no_invocation``
from the bootstrap without a frame.

Each frame is a 4-byte big-endian length, then UTF-8 JSON. The app reads
the length first and stops the worker when it passes 4 MiB. The bootstrap
sends a smaller frame in place of a result that is too large.

**Warnings** (TASK-82.4). During each invocation the bootstrap collects
the warnings of the code: each record of the ``logging`` module at level
WARNING or higher (a log record factory, so the handlers and the
``basicConfig`` of the code do not change), and each warning of the
``warnings`` module (``warnings.showwarning``). Items of the same source
and place merge, with a count and the newest text; at most
``MAX_WARNINGS`` items. The ``result`` and ``error`` frames carry them.
The warnings filter ``always`` comes last, so a warning that the default
filters show once shows in each invocation; the filters of the code and
the default ignore rules still come first. The warnings still go to
stderr, but in one invocation only the first warning of each category and
file goes there. The bootstrap writes each lone surrogate in a text as a
backslash escape, so each text encodes as UTF-8.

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
# The most warning items in one result or error frame (TASK-82.4), and the
# most bytes of their JSON form: the frame keeps 64 KiB for them.
MAX_WARNINGS = 20
MAX_WARNING_BYTES = 32768
FILE_NAME = "worker.py"

BOOTSTRAP_CODE = f"""\
import asyncio, importlib, inspect, io, json, logging, os, site, struct, sys
import threading, traceback, types, warnings

MAX_FRAME = {MAX_FRAME}
MAX_WARNINGS = {MAX_WARNINGS}
MAX_WARNING_BYTES = {MAX_WARNING_BYTES}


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
_typed = "--invocation" in sys.argv and _option("--invocation") == "typed"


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


_lock = threading.Lock()
_state = {{"active": False, "seq": 0, "dropped": 0}}

# The warnings of the active invocation, by source and place, and the keys
# of the warnings that went to stderr in it.
_warned = {{}}
_forwarded = set()


# A lone surrogate (from os.fsdecode or surrogateescape data) cannot encode
# as UTF-8. The text keeps it as a backslash escape, as stderr does.
def _clean(value):
    return str(value).encode("utf-8", "backslashreplace").decode("utf-8")


def _note(kind, source, level, path, function, line, text):
    if not _state["active"]:
        return
    key = (kind, source, level, path, function)
    item = _warned.get(key)
    if item is None:
        if len(_warned) >= MAX_WARNINGS:
            _state["dropped"] += 1
            return
        item = _warned[key] = {{
            "kind": kind, "source": _clean(source)[:200],
            "level": _clean(level)[:20], "file": _clean(path)[-300:],
            "function": _clean(function)[:200],
            "line": max(0, int(line or 0)), "text": "", "count": 0,
        }}
    item["count"] += 1
    item["text"] = _clean(text)[-2000:]


_record_factory = logging.getLogRecordFactory()


# A record factory, not a handler: the logging set-up of the code
# (basicConfig, dictConfig, logging.lastResort) stays as it is.
def _log_record(*args, **kwargs):
    record = _record_factory(*args, **kwargs)
    try:
        if record.levelno >= logging.WARNING:
            _note("log", record.name, record.levelname, record.pathname,
                  record.funcName, record.lineno, record.getMessage())
    except Exception:
        pass
    return record


logging.setLogRecordFactory(_log_record)
warnings.simplefilter("always", append=True)
_showwarning = warnings.showwarning


# During an invocation only the first warning of each source and place goes
# to stderr, so a warning in a loop does not fill stderr. The count of the
# item holds the rest.
def _show(message, category, filename, lineno, file=None, line=None):
    first = True
    try:
        _note("warning", category.__qualname__, "WARNING", filename, "",
              lineno, message)
        if _state["active"]:
            key = (category.__qualname__, filename)
            first = key not in _forwarded and len(_forwarded) < 1000
            if first:
                _forwarded.add(key)
    except Exception:
        pass
    if first:
        _showwarning(message, category, filename, lineno, file, line)


warnings.showwarning = _show


# A bad item drops the warnings of the invocation, never the worker.
def _take_warnings(frame):
    items = list(_warned.values())
    dropped = _state["dropped"]
    try:
        while items and len(
            json.dumps(items, ensure_ascii=False, allow_nan=False).encode()
        ) > MAX_WARNING_BYTES:
            items.pop()
            dropped += 1
    except Exception:
        dropped += len(items)
        items = []
    frame["warnings"] = items
    frame["warnings_dropped"] = dropped
    _warned.clear()
    _forwarded.clear()
    _state["dropped"] = 0
    return frame


def _fail(code, message):
    return {{"ok": False, "error": {{"code": code, "message": message}}}}


# Send one tool call. Return the reply: ok and data, or ok and error. The
# app takes the agent and the invocation from the channel, never the frame.
def _call(tool, args):
    with _lock:
        if not _state["active"]:
            return _fail("no_invocation", "no invocation runs: a call must "
                         "come from the entry function while it runs")
        _state["seq"] += 1
        seq = _state["seq"]
        _send({{"type": "call", "seq": seq, "tool": tool, "args": args}})
        reply = _recv()
        if reply is None:
            os._exit(70)
        if reply.get("type") != "call_result" or reply.get("seq") != seq:
            return _fail("protocol", "the app sent an unexpected frame")
        return reply


_channel = types.ModuleType("_hagent_channel")
_channel.call = _call
sys.modules["_hagent_channel"] = _channel


# Each text goes through _clean: an exception with a lone surrogate still
# reaches the app as an error frame, and the worker keeps running.
def _describe(err):
    frames = traceback.extract_tb(err.__traceback__)
    return {{
        "exc_type": _clean(type(err).__qualname__)[:200],
        "message": _clean(err)[:4000],
        "traceback": _clean("".join(traceback.format_exception(err)))[-16000:],
        "frames": [[_clean(f.filename), _clean(f.name), f.lineno or 0]
                   for f in frames][-50:],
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
        # invocation = "typed" in agent.toml: the function gets the typed
        # hagent.Invocation. It needs the client library.
        parse = None
        if _typed:
            parse = importlib.import_module("hagent.types").parse_invocation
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
        _warned.clear()
        _forwarded.clear()
        _state["dropped"] = 0
        with _lock:
            _state["active"] = True
        try:
            argument = message.get("invocation")
            if parse is not None:
                argument = parse(argument)
            value = function(argument)
            if inspect.isawaitable(value):
                value = loop.run_until_complete(value)
        except BaseException as err:
            frame = {{"type": "error", "id": ident, **_describe(err)}}
        else:
            frame = _result(ident, value)
        with _lock:
            _state["active"] = False
            _send(_take_warnings(frame))


sys.exit(main())
"""
