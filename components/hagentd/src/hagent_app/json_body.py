"""The JSON steps of one model call: read the body, then write the bytes for
the provider.

A small body uses them in the app (``InlineBody``). For a large one, a
sub-interpreter imports this module and runs the entry functions ``read``,
``write`` and ``drop`` (``machine.json_worker``). So both use the same rules.

A **sub-interpreter** is a second Python interpreter in the process of the
app. It has its own interpreter lock, so its work does not stop the event loop.
It loads only some compiled modules: this module must import only the standard
library and the JSON helpers.

``answer`` reads the usage of a whole answer of the provider. The answer of a
decision can have hundreds of thousands of values, and it goes to the agent as the
provider sent it.

The entry functions never raise. Each returns a tuple: ``OK`` and its values,
``REFUSED`` and a text for the agent, or ``FAULT`` and the name of the error.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any, Literal, NamedTuple, Protocol

from hagent_app import json_text
from hagent_app.json_effort import Effort, effort
from hagent_app.json_fields import Finding, findings, limit_searches, searches
from hagent_app.json_media import Family, Media, media
from hagent_app.json_searches import SearchCalls

# The lifetimes of a cache mark (``cache_control``).
type CacheMark = Literal["5m", "1h"]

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
# The fields that hold a JSON schema.
_SCHEMAS = frozenset({"input_schema", "parameters", "schema"})
# More than the bytes of ``Changes.usage`` and ``Changes.searches``. A good request
# has at most ``json_fields.MAX_FINDINGS`` web searches.
_ADDED_BYTES = 1000
# The characters that the writer encodes at a time.
_PART = 256 * 1024


class Fields(NamedTuple):
    """What the app reads from the body of a model call."""

    # The count of the values and the keys of the body.
    values: int
    # ``None`` when the body has no usable model name.
    model: str | None
    stream: bool
    # The highest output limit of the body, or ``None``.
    output_limit: int | None
    # The count of the answers (``n``).
    choices: int
    # The token budget for the thinking, or 0.
    thinking: int
    # The program asks for the usage of a chat stream.
    wants_usage: bool
    # The names of ``FALLBACKS`` that the body has.
    fallbacks: tuple[str, ...]
    # The longest lifetime of the cache marks (``cache_mark``), or ``None``.
    cache_mark: CacheMark | None
    # The cache lifetime that an OpenAI field names, or ``None``.
    cache_lifetime: str | None
    effort: Effort
    # What the relay refuses (``json_fields``).
    findings: tuple[Finding, ...]
    # The most web searches of the provider in this call (``json_fields.searches``).
    searches: int


class Content(NamedTuple):
    """The bytes for the provider: UTF-8 JSON."""

    data: bytes | memoryview
    # The size of the same JSON in ASCII (``json_text.ascii_size``).
    ascii_size: int
    media: Media = Media()


class Changes(NamedTuple):
    """What the app changes in the body."""

    model: str
    # These fields replace the fields of the agent.
    force: Mapping[str, Any]
    # A field of the agent wins over these fields.
    default: Mapping[str, Any]
    # The new lifetime of the cache marks (``lower_marks``): ``as_sent``, or a
    # shorter one for a small rest of the budget, or ``None`` for no marks.
    marks: CacheMark | Literal["as_sent"] | None = "as_sent"
    family: Family | None = None
    # Ask for the usage of a chat stream (``stream_options.include_usage``).
    usage: bool = False
    # Set the limit of the web searches (``json_fields.limit_searches``).
    searches: bool = False


class ModelBody(Protocol):
    """The body of one model call."""

    @property
    def fields(self) -> Fields: ...

    async def write(self, changes: Changes, *, keep: bool = False) -> Content:
        """The bytes for the provider. The parsed body goes, but with ``keep``
        it stays for one more ``write``."""

    async def drop(self) -> None:
        """Drop the parsed body, also after a refusal of the app."""


class BodyRefusedError(ValueError):
    """The body is not the JSON of a model call. The text is for the agent."""


def whole(value: Any) -> int:
    """A JSON integer, or 0 for each other value."""
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _marked(body: Any) -> Iterator[dict[str, Any]]:
    """Each object in ``body`` with a cache mark (``cache_control``, the form of
    Anthropic): the body, a tool, a system block, a message block or a block in a
    tool result. The input of a tool call and a JSON schema are data of the agent,
    so a key of this name there is no mark."""
    open_values = [body]
    while open_values:
        value = open_values.pop()
        if isinstance(value, dict):
            if isinstance(value.get("cache_control"), dict):
                yield value
            call = str(value.get("type")).endswith("tool_use")
            open_values.extend(
                v
                for k, v in value.items()
                if isinstance(v, dict | list)
                and k not in _SCHEMAS
                and not (call and k == "input")
            )
        else:
            open_values.extend(v for v in value if isinstance(v, dict | list))


def cache_mark(body: Any) -> CacheMark | None:
    """The longest lifetime of the cache marks in ``body``, or ``None`` with no
    mark. An unknown lifetime counts as the longest one."""
    found: CacheMark | None = None
    for value in _marked(body):
        if value["cache_control"].get("ttl") not in (None, "5m"):
            return "1h"
        found = "5m"
    return found


def lower_marks(body: Any, lifetime: CacheMark | None) -> None:
    """Give each cache mark in ``body`` the lifetime of 5 minutes, or remove the
    marks (``None``). The body never grows: 5 minutes is the default."""
    for value in list(_marked(body)):
        if lifetime is None:
            del value["cache_control"]
        else:
            value["cache_control"].pop("ttl", None)


def _inner(body: Mapping[str, Any], name: str, key: str) -> Any:
    value = body.get(name)
    return value.get(key) if isinstance(value, dict) else None


def _thinking(body: Mapping[str, Any]) -> int:
    """The token budget for the thinking: ``reasoning`` of OpenRouter or
    ``thinking`` of Anthropic."""
    return max(
        0,
        whole(_inner(body, "reasoning", "max_tokens")),
        whole(_inner(body, "thinking", "budget_tokens")),
    )


def _openai_lifetime(body: Mapping[str, Any]) -> str | None:
    named = _inner(body, "prompt_cache_options", "ttl")
    for value in (named, body.get("prompt_cache_retention")):
        if isinstance(value, str) and value in _OPENAI_LIFETIMES:
            return value
    return None


def parse(raw: json_text.Raw, family: Family) -> tuple[dict[str, Any], Fields]:
    """The value and the fields of a body of ``family``. Raise
    ``BodyRefusedError``."""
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
        output_limit=max(
            (whole(value) for name in _LIMITS if (value := body.get(name)) is not None),
            default=None,
        ),
        choices=max(1, whole(body.get("n"))),
        thinking=_thinking(body),
        wants_usage=_inner(body, "stream_options", "include_usage") is True,
        fallbacks=tuple(name for name in FALLBACKS if name in body),
        cache_mark=cache_mark(body),
        cache_lifetime=_openai_lifetime(body),
        effort=effort(body),
        findings=findings(family, body),
        searches=searches(family, body),
    )


def change(body: dict[str, Any], changes: Changes) -> None:
    """Apply ``changes`` to ``body``."""
    body["model"] = changes.model
    body.update(changes.force)
    for name, value in changes.default.items():
        body.setdefault(name, value)
    if changes.usage:
        options = body.get("stream_options") or {}
        body["stream_options"] = {**options, "include_usage": True}
    if changes.searches and changes.family is not None:
        limit_searches(changes.family, body)
    if changes.marks != "as_sent":
        lower_marks(body, changes.marks)


def max_size(size: int, count: int, changes: Changes) -> int:
    """The most bytes that the writer makes from a body of ``size`` bytes with
    ``count`` values."""
    extra = json_text.dumps([changes.model, changes.force, changes.default])
    return json_text.dump_size(size, count) + len(extra) + _ADDED_BYTES


class InlineBody:
    """A small body. Its steps run in the app."""

    def __init__(self, raw: json_text.Raw, family: Family) -> None:
        self._body, self.fields = parse(raw, family)

    async def write(self, changes: Changes, *, keep: bool = False) -> Content:
        change(self._body, changes)
        attachments = media(self._body, changes.family, changes.model)
        text = json_text.dumps(self._body, ensure_ascii=False)
        if not keep:
            self._body = {}
        data = json_text.encode(text)
        return Content(data, json_text.ascii_size(data), attachments)

    async def drop(self) -> None:
        self._body = {}


# ------------------------------------------- the entries of a sub-interpreter

# The parsed body between ``read`` and ``write``. One body is in the worker at
# a time.
_bodies: list[dict[str, Any]] = []


def _read(raw: memoryview, family: Family) -> tuple[Any, ...]:
    _bodies.clear()
    try:
        body, fields = parse(raw, family)
    except BodyRefusedError as err:
        return REFUSED, str(err)
    except BaseException as err:
        return FAULT, type(err).__name__
    _bodies.append(body)
    return OK, *fields


def read(raw: memoryview, family: Family) -> tuple[Any, ...]:
    """``parse`` of ``raw``. The values are those of ``Fields``."""
    found = _read(raw, family)
    # The frames of ``_read`` are gone, so nothing else uses the view.
    raw.release()
    return found


def _write(out: memoryview, changes: Changes, *, keep: bool) -> tuple[Any, ...]:
    try:
        body = _bodies[-1] if keep else _bodies.pop()
        change(body, changes)
        attachments = media(body, changes.family, changes.model)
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
    return OK, size, ascii_size, tuple(attachments)


def write(  # noqa: PLR0913, PLR0917 - plain values for a sub-interpreter
    out: memoryview,
    model: str,
    force: dict[str, Any],
    default: dict[str, Any],
    marks: CacheMark | Literal["as_sent"] | None,
    keep: bool,
    family: Family | None,
    usage: bool = False,
    searches: bool = False,
) -> tuple[Any, ...]:
    """Change the body of the last ``read`` and write it to ``out``. The
    values are the size, the ASCII size and the media counts."""
    changes = Changes(model, force, default, marks, family, usage, searches)
    found = _write(out, changes, keep=keep)
    out.release()
    return found


def answer(raw: memoryview) -> tuple[Any, ...]:
    """Extract only the fields of a non-streaming answer that the meter reads."""
    try:
        value, _count = json_text.loads_counted(raw)
        fields: dict[str, Any] = {}
        if isinstance(value, dict):
            # Keep the output items and their IDs in this interpreter.
            calls = SearchCalls()
            calls.read(value)
            if calls:
                fields["web_searches"] = len(calls)
            usage = value.get("usage")
            if isinstance(usage, dict):
                fields["usage"] = usage
            provider = value.get("provider")
            if isinstance(provider, str):
                fields["provider"] = provider
        found = json_text.dumps(fields)
        if len(found) > 64 * 1024:
            return OK, "{}"
    except json_text.JsonLimitError:
        # The provider already ran. Forward the bytes within the wire
        # limit and estimate usage when we cannot inspect the JSON safely.
        return OK, "{}"
    except ValueError:
        return REFUSED, "it is not JSON"
    except BaseException as err:
        return FAULT, type(err).__name__
    finally:
        raw.release()
    return OK, found


def drop() -> tuple[str]:
    """Drop the body of the last ``read``."""
    _bodies.clear()
    return (OK,)
