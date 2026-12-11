"""The JSON steps of one model call: read the body, then write the bytes for
the provider.

A small body uses them in the app (``InlineBody``). For a large one, a
sub-interpreter imports this module and runs the entry functions ``read``,
``write`` and ``drop`` (``machine.json_worker``). So both use the same rules.

A **sub-interpreter** is a second Python interpreter in the process of the
app. It has its own interpreter lock, so its work does not stop the event loop.
It loads only some compiled modules: this module must import only the standard
library and ``json_text``.

The entry functions never raise. Each returns a tuple: ``OK`` and its values,
``REFUSED`` and a text for the agent, or ``FAULT`` and the name of the error.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NamedTuple, Protocol

from hagent_app import json_text

OK, REFUSED, FAULT = "ok", "refused", "fault"
# No provider has a longer model name. The name goes to the app and into the
# refusals.
MAX_MODEL_CHARS = 1000
# The body fields of OpenRouter that can serve a model other than the checked
# one: a model fallback list and its route.
FALLBACKS = ("models", "route")
_LIMITS = ("max_tokens", "max_completion_tokens", "max_output_tokens")
# The lifetimes that the cache fields of an OpenAI request can name.
_OPENAI_LIFETIMES = frozenset({"in_memory", "30m", "12h", "24h"})
# The characters that the writer encodes at a time.
_PART = 256 * 1024


class Fields(NamedTuple):
    """What the app reads from the body of a model call."""

    # The count of the values and the keys of the body.
    values: int
    # ``None`` when the body has no usable model name.
    model: str | None
    stream: bool
    # The highest output limit of the body, or 0.
    output_limit: int
    # The names of ``FALLBACKS`` that the body has.
    fallbacks: tuple[str, ...]
    # The longest lifetime of the cache marks (``cache_mark``), or ``None``.
    cache_mark: str | None
    # The cache lifetime that an OpenAI field names, or ``None``.
    cache_lifetime: str | None


class Content(NamedTuple):
    """The bytes for the provider: UTF-8 JSON."""

    data: bytes | memoryview
    # The size of the same JSON in ASCII (``json_text.ascii_size``).
    ascii_size: int


class Changes(NamedTuple):
    """What the app changes in the body."""

    model: str
    # These fields replace the fields of the agent.
    force: Mapping[str, Any]
    # A field of the agent wins over these fields.
    default: Mapping[str, Any]


class ModelBody(Protocol):
    """The body of one model call."""

    @property
    def fields(self) -> Fields: ...

    async def write(self, changes: Changes) -> Content:
        """The bytes for the provider. Call it once: the parsed body goes."""

    async def drop(self) -> None:
        """Drop the parsed body, also after a refusal of the app."""


class BodyRefusedError(ValueError):
    """The body is not the JSON of a model call. The text is for the agent."""


def whole(value: Any) -> int:
    """A JSON integer, or 0 for each other value."""
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def cache_mark(body: Any) -> str | None:
    """The longest lifetime of the cache marks in ``body`` (``cache_control``,
    the form of Anthropic), ``5m`` or ``1h``, or ``None`` with no mark.

    A mark can stand on the body, a tool, a system block, a message block and a
    block in a tool result. So this looks at each object. A key of this name in
    the data of a tool call also counts: the reservation is then too high, and
    never too low. An unknown lifetime counts as the longest one."""
    found: str | None = None
    open_values = [body]
    while open_values:
        value = open_values.pop()
        if isinstance(value, dict):
            mark = value.get("cache_control")
            if isinstance(mark, dict):
                ttl = mark.get("ttl")
                if ttl is not None and ttl != "5m":
                    return "1h"
                found = "5m"
            open_values.extend(v for v in value.values() if isinstance(v, dict | list))
        else:
            open_values.extend(v for v in value if isinstance(v, dict | list))
    return found


def _openai_lifetime(body: Mapping[str, Any]) -> str | None:
    options = body.get("prompt_cache_options")
    named = options.get("ttl") if isinstance(options, dict) else None
    for value in (named, body.get("prompt_cache_retention")):
        if isinstance(value, str) and value in _OPENAI_LIFETIMES:
            return value
    return None


def parse(raw: json_text.Raw) -> tuple[dict[str, Any], Fields]:
    """The value and the fields of a body. Raise ``BodyRefusedError``."""
    try:
        body, count = json_text.loads_counted(raw)
    except json_text.JsonLimitError as err:
        raise BodyRefusedError(str(err)) from None
    except ValueError:
        msg = "the body is not JSON"
        raise BodyRefusedError(msg) from None
    if not isinstance(body, dict):
        msg = "the body is not an object"
        raise BodyRefusedError(msg)
    model = body.get("model")
    if not isinstance(model, str) or not model.strip():
        model = None
    elif len(model) > MAX_MODEL_CHARS:
        msg = f"the model name has more than {MAX_MODEL_CHARS} characters"
        raise BodyRefusedError(msg)
    return body, Fields(
        values=count,
        model=model,
        stream=bool(body.get("stream")),
        output_limit=max(0, *(whole(body.get(name)) for name in _LIMITS)),
        fallbacks=tuple(name for name in FALLBACKS if name in body),
        cache_mark=cache_mark(body),
        cache_lifetime=_openai_lifetime(body),
    )


def change(body: dict[str, Any], changes: Changes) -> None:
    """Apply ``changes`` to ``body``."""
    body["model"] = changes.model
    body.update(changes.force)
    for name, value in changes.default.items():
        body.setdefault(name, value)


def max_size(size: int, count: int, changes: Changes) -> int:
    """The most bytes that the writer makes from a body of ``size`` bytes with
    ``count`` values."""
    extra = json_text.dumps([changes.model, changes.force, changes.default])
    return json_text.dump_size(size, count) + len(extra)


class InlineBody:
    """A small body. Its steps run in the app."""

    def __init__(self, raw: json_text.Raw) -> None:
        self._body, self.fields = parse(raw)

    async def write(self, changes: Changes) -> Content:
        change(self._body, changes)
        text = json_text.dumps(self._body, ensure_ascii=False)
        self._body = {}
        data = json_text.encode(text)
        return Content(data, json_text.ascii_size(data))

    async def drop(self) -> None:
        self._body = {}


# ------------------------------------------- the entries of a sub-interpreter

# The parsed body between ``read`` and ``write``. One body is in the worker at
# a time.
_bodies: list[dict[str, Any]] = []


def _read(raw: memoryview) -> tuple[Any, ...]:
    _bodies.clear()
    try:
        body, fields = parse(raw)
    except BodyRefusedError as err:
        return REFUSED, str(err)
    except BaseException as err:
        return FAULT, type(err).__name__
    _bodies.append(body)
    return OK, *fields


def read(raw: memoryview) -> tuple[Any, ...]:
    """``parse`` of ``raw``. The values are those of ``Fields``."""
    found = _read(raw)
    # The frames of ``_read`` are gone, so nothing else uses the view.
    raw.release()
    return found


def _write(out: memoryview, changes: Changes) -> tuple[Any, ...]:
    try:
        body = _bodies.pop()
        change(body, changes)
        text = json_text.dumps(body, ensure_ascii=False)
        del body
        size = ascii_size = 0
        for start in range(0, len(text), _PART):
            part = json_text.encode(text[start : start + _PART])
            out[size : size + len(part)] = part  # raises when it does not fit
            size += len(part)
            ascii_size += json_text.ascii_size(part)
    except BaseException as err:
        _bodies.clear()
        return FAULT, type(err).__name__
    return OK, size, ascii_size


def write(
    out: memoryview, model: str, force: dict[str, Any], default: dict[str, Any]
) -> tuple[Any, ...]:
    """Change the body of the last ``read`` and write it to ``out``. The
    values are the size and the ASCII size."""
    found = _write(out, Changes(model, force, default))
    out.release()
    return found


def drop() -> tuple[str]:
    """Drop the body of the last ``read``."""
    _bodies.clear()
    return (OK,)
