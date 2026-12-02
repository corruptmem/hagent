"""The invocation contract of code agents (design-code-first 9.1 and 12).

Terms:

- **Invocation data**: the JSON object that the entry function receives.
  TASK-66.5 adds the typed ``hagent.Invocation`` of the client library on
  top of it. Until then the function receives the plain object.
- **Result**: the value that the entry function returns. The worker is
  untrusted, so the app checks each result here (``check_result``). The
  worker only serialises it.
- **Fingerprint**: a short key that names one kind of failure. The app
  merges failures with the same fingerprint (design-code-first 12).
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import math
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from hagent_app.json_schema import SchemaRefusedError, safe_validator, schema_errors
from hagent_app.outputs.spec import OutputSpec, OutputValueError, check_value
from hagent_app.sandbox.launcher import CODE_MOUNT, hint_in

type InvocationKind = Literal["event", "schedule", "call", "peer", "input", "test"]
type Mode = Literal["live", "shadow", "test"]

# The router source of each invocation kind that the runtime runs now.
# Test invocations (``code.test_invoke``, design-code-first 9.5) run in a
# new sandbox process in TASK-66.8. Chat, review, system, fork and parent
# invocations do not exist for code agents (design-code-first 11 and 18).
SOURCE_KINDS: dict[str, InvocationKind] = {
    "event": "event",
    "schedule": "schedule",
    "invoke": "call",
    "ai_task": "call",
    "ai_task_evaluate": "call",
    "assist": "call",
    "peer": "peer",
    # A change of a declared input in HA (TASK-83).
    "input": "input",
}
# The largest result (design-code-first 9.1).
MAX_RESULT_BYTES = 1024 * 1024
# The check code of a NaN or infinite number in a result.
NON_FINITE = "non_finite"
MAX_ATTENTION_CHARS = 2000
# The most seconds of one result check off the event loop.
CHECK_SECONDS = 10.0
# The threads of the result checks (``check_result_async``). The pool is
# not the default pool of the event loop, so a slow check never stops the
# other thread work of the app.
CHECK_WORKERS = 2
_CHECK_POOL = ThreadPoolExecutor(
    max_workers=CHECK_WORKERS, thread_name_prefix="hagent-result-check"
)
# The folder of the agent code in the sandbox. The fingerprint of an
# exception names the deepest frame in it.
CODE_SRC = f"{CODE_MOUNT}/src/"


def invocation_kind(source: str) -> InvocationKind | None:
    """The invocation kind of a router source, or ``None``."""
    return SOURCE_KINDS.get(source)


def invocation_data(  # noqa: PLR0913 - one argument for each field
    *,
    invocation_id: str,
    agent_id: str,
    kind: InvocationKind,
    now: datetime,
    mode: Mode,
    commit: str | None,
    dirty: bool,
    text: str | None,
    data: Mapping[str, Any],
    caller: Mapping[str, Any],
    result_schema: Mapping[str, Any] | None,
    inputs: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The invocation data of design-code-first 9.1.

    ``data`` is the caller data of the router (``turn_data``): for an event
    the merged changes, for a schedule the schedule data, for a peer the
    sender block, for an input the input block. ``caller`` is the metadata
    of the source. ``inputs`` holds the current value of each declared
    input of the agent (TASK-83), by key.
    """
    return {
        "id": invocation_id,
        "agent_id": agent_id,
        "kind": kind,
        "now": now.isoformat(),
        "mode": mode,
        "commit": {"sha": commit, "dirty": dirty},
        "text": text,
        "data": dict(data),
        "caller": dict(caller),
        "result_schema": None if result_schema is None else dict(result_schema),
        "inputs": dict(inputs or {}),
    }


class Result(BaseModel):
    """The result of the entry function (design-code-first 9.1)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    outputs: dict[str, JsonValue] = Field(default_factory=dict)
    response: JsonValue = None
    attention: str | None = Field(default=None, max_length=MAX_ATTENTION_CHARS)
    log: JsonValue = None


@dataclass(frozen=True, slots=True)
class ResultError:
    """One error of a result check. ``loc`` is the path in the result."""

    code: str
    loc: tuple[str | int, ...]
    msg: str

    def to_data(self) -> dict[str, Any]:
        """The JSON form of the record."""
        return {"code": self.code, "loc": list(self.loc), "msg": self.msg}


@dataclass(frozen=True, slots=True)
class Checked:
    """The outcome of ``check_result``: a valid result, or the errors."""

    result: Result | None
    errors: tuple[ResultError, ...] = field(default=())

    @property
    def ok(self) -> bool:
        """True for a valid result."""
        return self.result is not None


@dataclass(frozen=True, slots=True)
class ReturnedValue:
    """What the worker sent for the return value of the entry function.

    ``value_type`` is the Python type name. ``unserialisable`` is True when
    the worker could not turn the value into JSON. ``size`` is the JSON size
    of a value that the worker did not send because it passed the frame
    limit, else ``None``.
    """

    value: Any
    value_type: str
    unserialisable: bool = False
    size: int | None = None


def _expected(
    kind: InvocationKind,
    request_schema: Mapping[str, Any] | None,
    result_type: str,
    schema: Mapping[str, Any] | None,
) -> tuple[bool, Mapping[str, Any] | None]:
    """Whether a ``call`` needs a response, and the schema of it."""
    if kind != "call":
        return False, None
    if request_schema is not None:
        return True, request_schema
    if result_type == "structured":
        return True, schema
    return result_type == "text", None


def non_finite_path(value: Any) -> tuple[str | int, ...] | None:
    """The path of the first NaN or infinite number in ``value``, or ``None``.

    The JSON parser of the frame accepts ``NaN``, ``Infinity`` and numbers
    such as ``1e999``. They are not JSON, so no record and no response may
    hold them (review-66.4 S1). The walk is a loop, not a recursion.
    """
    stack: list[tuple[tuple[str | int, ...], Any]] = [((), value)]
    while stack:
        path, item = stack.pop()
        if isinstance(item, float) and not math.isfinite(item):
            return path
        if isinstance(item, dict):
            stack.extend(((*path, str(k)), v) for k, v in item.items())
        elif isinstance(item, list):
            stack.extend(((*path, n), v) for n, v in enumerate(item))
    return None


def check_result(  # noqa: PLR0913 - one argument for each check input
    returned: ReturnedValue,
    *,
    specs: Mapping[str, OutputSpec],
    kind: InvocationKind,
    request_schema: Mapping[str, Any] | None = None,
    result_type: str = "none",
    schema: Mapping[str, Any] | None = None,
) -> Checked:
    """Check a returned value against the rules of design-code-first 9.1.

    - The value is a ``Result`` (the worker sends its JSON form), a mapping
      that validates as one, or ``None`` (an empty result).
    - Each output key names an output of the agent, and each value passes
      the check of its spec (``check_value``, which holds the HA limit of
      255 characters).
    - A ``call`` with an expected result type has a ``response`` of that
      type: text, or a value for the JSON schema.
    - The JSON form of the result has at most 1 MiB.
    - ``attention`` has at most 2000 characters.
    """
    if returned.unserialisable:
        return _invalid(
            "wrong_type",
            (),
            f"the entry function returned a {returned.value_type}; it must "
            "return a Result, a mapping or None",
        )
    bad = non_finite_path(returned.value)
    if bad is not None:
        # The location is the field (``outputs`` keeps its key), so one
        # fingerprint groups the failure. The message has the full path.
        field = bad[:2] if bad[:1] == ("outputs",) else bad[:1]
        where = ".".join(str(p) for p in bad) or "the result"
        return _invalid(
            NON_FINITE,
            field,
            f"the number at {where} is NaN or infinite; JSON has no such number",
        )
    if returned.size is not None or _size(returned.value) > MAX_RESULT_BYTES:
        size = returned.size or _size(returned.value)
        return _invalid(
            "too_large",
            (),
            f"the result has {size} bytes; the limit is {MAX_RESULT_BYTES}",
        )
    value = {} if returned.value is None else returned.value
    if not isinstance(value, dict):
        return _invalid(
            "wrong_type",
            (),
            f"the entry function returned a {returned.value_type}; it must "
            "return a Result, a mapping or None",
        )
    try:
        result = Result.model_validate(value)
    except ValidationError as err:
        return Checked(
            None,
            tuple(
                ResultError(e["type"], tuple(e["loc"]), e["msg"])
                for e in err.errors(include_url=False, include_input=False)
            ),
        )
    errors: list[ResultError] = []
    for key, raw in result.outputs.items():
        spec = specs.get(key)
        if spec is None:
            errors.append(
                ResultError(
                    "unknown_output", ("outputs", key), f"no output {key!r} exists"
                )
            )
            continue
        try:
            check_value(spec, raw)
        except OutputValueError as err:
            errors.append(ResultError("invalid_value", ("outputs", key), str(err)))
    needed, response_schema = _expected(kind, request_schema, result_type, schema)
    if needed:
        errors.extend(_check_response(result.response, response_schema))
    return Checked(None, tuple(errors)) if errors else Checked(result)


async def check_result_async(returned: ReturnedValue, **kwargs: Any) -> Checked:
    """``check_result`` in the check pool, with a time limit of ``CHECK_SECONDS``.

    The check of a result of 1 MiB can take a few tenths of a second, so it
    runs in a thread and not on the event loop. The step budget of the
    schema check (``json_schema.MAX_CHECK_STEPS``) bounds its work, so each
    check ends by itself in about 1 s or less. The time limit is only a
    backstop: Python cannot stop a thread, so a check past the limit runs on
    in its thread. The checks use a pool of their own (``_CHECK_POOL``), so
    that they never fill the default pool of the event loop, which the other
    ``asyncio.to_thread`` calls use.
    """
    loop = asyncio.get_running_loop()
    task = loop.run_in_executor(
        _CHECK_POOL, functools.partial(check_result, returned, **kwargs)
    )
    try:
        return await asyncio.wait_for(task, CHECK_SECONDS)
    except TimeoutError:
        return _invalid(
            "check_timeout",
            ("response",),
            f"the check of the result took more than {CHECK_SECONDS:g} s",
        )


def _check_response(
    response: Any, schema: Mapping[str, Any] | None
) -> list[ResultError]:
    if response is None:
        return [
            ResultError("missing_response", ("response",), "a call needs a response")
        ]
    if schema is None:
        if not isinstance(response, str):
            return [
                ResultError("wrong_type", ("response",), "the response must be text")
            ]
        return []
    # The safe validator (``json_schema.py``): no remote reference, a
    # linear-time regular expression engine and a size limit.
    try:
        errors = schema_errors(safe_validator(schema), response)
    except SchemaRefusedError as err:
        return [ResultError(err.code, ("response",), str(err)[:500])]
    return [
        ResultError(
            "schema",
            ("response", *(str(p) for p in e.absolute_path)),
            e.message[:500],
        )
        for e in errors
    ]


def _invalid(code: str, loc: tuple[str | int, ...], msg: str) -> Checked:
    return Checked(None, (ResultError(code, loc, msg),))


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str).encode())


# ------------------------------------------------------------ fingerprints

# The fingerprint of an agent.toml that is not valid.
AGENT_TOML_FINGERPRINT = "agent_toml:invalid"

# The most characters of one part of a fingerprint. Agent code controls the
# parts (a class name, a file name, a function name, a result key), so a
# fingerprint has at most 4 parts of this length and stays far below the
# limit of the unblock route (1000 characters).
MAX_FINGERPRINT_PART = 120
# The characters of the hash that replaces the end of a long part.
_PART_HASH = 16


def fingerprint_part(text: str) -> str:
    """One part of a fingerprint.

    Line breaks, backticks and other characters that do not print become
    ``_``. A part longer than ``MAX_FINGERPRINT_PART`` keeps its start and
    ends with ``~`` and a hash of the full text. The same text always gives
    the same part.
    """
    clean = "".join("_" if c == "`" or not c.isprintable() else c for c in text)
    if len(clean) <= MAX_FINGERPRINT_PART:
        return clean
    digest = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
    keep = MAX_FINGERPRINT_PART - _PART_HASH - 1
    return f"{clean[:keep]}~{digest[:_PART_HASH]}"


def deepest_code_frame(
    frames: Sequence[Sequence[Any]],
) -> tuple[str, str] | None:
    """The file (relative to ``/code/src``) and the function of the deepest
    frame in the agent code, or ``None``."""
    for frame in reversed(frames):
        if len(frame) < 2:  # noqa: PLR2004 - file and function
            continue
        filename, function = str(frame[0]), str(frame[1])
        if filename.startswith(CODE_SRC):
            return filename.removeprefix(CODE_SRC), function
    return None


def exception_fingerprint(
    exc_type: str, frames: Sequence[Sequence[Any]], kind: str
) -> str:
    """``exception:<type>:<file>:<function>``, from the deepest frame in
    ``/code/src``. Without such a frame: ``exception:<type>:<kind>``."""
    frame = deepest_code_frame(frames)
    name = fingerprint_part(exc_type)
    if frame is None:
        return f"exception:{name}:{fingerprint_part(kind)}"
    return f"exception:{name}:{fingerprint_part(frame[0])}:{fingerprint_part(frame[1])}"


def limit_fingerprint(limit: str, kind: str, stderr: bytes) -> str:
    """``limit:<name>:<kind>``. A timeout whose error output has the
    processes hint gets ``thread_start``: a library that cannot start a
    thread can hang without an exception (design-code-first 12)."""
    if limit == "timeout" and hint_in(stderr) == "processes":
        return f"limit:thread_start:{fingerprint_part(kind)}"
    return f"limit:{fingerprint_part(limit)}:{fingerprint_part(kind)}"


def invalid_fingerprint(errors: Sequence[ResultError]) -> str:
    """``invalid_result:<code>:<path>`` of the first error."""
    first = errors[0] if errors else ResultError("unknown", (), "")
    path = ".".join(str(p) for p in first.loc)
    return f"invalid_result:{fingerprint_part(first.code)}:{fingerprint_part(path)}"


def missing_outputs(
    required: Mapping[str, Sequence[str]],
    kind: str,
    written: Iterable[str],
) -> list[str]:
    """The required outputs (TASK-108) that an invocation of ``kind`` did not
    write, sorted. ``required`` maps each key to its invocation kinds (empty:
    each kind). A write is a key in ``Result.outputs`` (``None``, which
    HA shows as unknown, counts) or in an ``output.set`` call that went
    through."""
    done = set(written)
    return sorted(
        key
        for key, kinds in required.items()
        if key not in done and (not kinds or kind in kinds)
    )


def missing_fingerprint(keys: Sequence[str], kind: str) -> str:
    """``missing_output:<keys>:<kind>``: the sorted keys, joined by commas."""
    return f"missing_output:{fingerprint_part(','.join(keys))}:{fingerprint_part(kind)}"


def missing_text(keys: Sequence[str], kind: str) -> str:
    """The error text of a missing required output."""
    return (
        f"the {kind} invocation ended without a write of the required "
        f"output(s) {', '.join(keys)}; return a value in Result.outputs "
        "or call output.set (to keep the current value, send it again "
        "unchanged; None sets the state unknown)"
    )


def import_fingerprint(exc_type: str, frames: Sequence[Sequence[Any]]) -> str:
    """``import:<type>:<file>`` of the deepest frame in ``/code/src``."""
    frame = deepest_code_frame(frames)
    where = fingerprint_part(frame[0]) if frame else "entry"
    return f"import:{fingerprint_part(exc_type)}:{where}"
