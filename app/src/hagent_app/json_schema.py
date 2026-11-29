"""Safe JSON schema validation for each schema that the app checks.

Terms:

- **Safe validator**: a ``Draft202012Validator`` with three limits. It
  fetches no remote document, it matches each regular expression with a
  linear-time engine, and it refuses a schema that is too large or too deep.
- **Linear-time engine**: the Rust ``regex`` crate of ``pydantic_core``. It
  does not backtrack, so the time of a match grows with the length of the
  text only. A pattern that the engine does not support (look-around and
  back-references) is refused.

A schema can come from HA (the structure of an AI task), from the operator
(the result schema of a definition) or from a recorded invocation. The app
never takes a schema from a model. Each schema still goes through
``safe_validator``, so that a later path cannot open these attacks:

- a ``$ref`` to a remote URL that makes the app send a request (server-side
  request forgery). The validator has a ``referencing.Registry`` with no
  retrieval, and a ``$ref`` or ``$dynamicRef`` must be a local ``#`` pointer;
- a pattern that backtracks for hours and blocks the event loop (regular
  expression denial of service). ``pattern``, ``patternProperties`` and
  ``additionalProperties`` use the linear-time engine. jsonschema matches
  ``patternProperties`` in ``unevaluatedProperties`` with ``re``, so a schema
  that has both keywords is refused;
- a subschema with ``$schema``, which makes jsonschema use its plain
  validator class (with ``re``). Only the root may name the dialect, and it
  must be draft 2020-12;
- a schema that ``jsonschema`` cannot read, which gives an internal error;
- a check whose work grows with no bound: a chain of ``oneOf`` branches
  with ``$ref`` doubles the work at each level, and the ``uniqueItems`` of
  jsonschema compares each pair of items that do not sort. Each check
  has a step budget (see below), and ``uniqueItems`` is linear.

Each failure is a ``SchemaRefusedError`` with a clear message.

**Step budget**: the most keyword calls of one ``schema_errors`` call
(``MAX_CHECK_STEPS``). A ``$ref`` or ``$dynamicRef`` costs ``REF_STEPS``,
because each one resolves a reference. ``uniqueItems`` costs one step for
each item. Each validator that ``descend`` and ``evolve`` make shares the
budget of the call, because the budget is in a context variable that
``schema_errors`` sets. A check past the budget raises
``CheckTooLargeError`` (``check_too_large``), so the work of each check
ends by itself, also on the event loop. One step takes 2 to 7 µs on the
development host, so the budget stops a check in less than about 1 s. A
result of 1 MiB with 14,000 plain objects needs about 126,000 steps.

The checks look at each value of the schema, also at data values such as
``const``, ``enum`` and ``default``: a local ``$ref`` can point into them.
Formats are annotations only: no format checker runs.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Callable, Iterator, Mapping
from contextvars import ContextVar
from itertools import islice
from typing import Any

from jsonschema import Draft202012Validator, ValidationError, validators
from jsonschema.exceptions import SchemaError
from jsonschema.protocols import Validator
from pydantic_core import SchemaError as CoreSchemaError
from pydantic_core import SchemaValidator, core_schema
from referencing import Registry
from referencing.exceptions import Unresolvable

# The most characters of the JSON of one schema, and its deepest nesting.
MAX_SCHEMA_CHARS = 64_000
MAX_SCHEMA_DEPTH = 32
MAX_PATTERN_CHARS = 1_000
REF_KEYS = ("$ref", "$dynamicRef")
# The step budget of one check (see the module docstring).
MAX_CHECK_STEPS = 200_000
REF_STEPS = 6
# The dialect of each schema. jsonschema switches to the plain validator
# class at a subschema with ``$schema``, so only the root may name it.
DIALECTS = frozenset(
    {
        "https://json-schema.org/draft/2020-12/schema",
        "https://json-schema.org/draft/2020-12/schema#",
    }
)


class SchemaRefusedError(ValueError):
    """The app does not use this schema. The message says why."""

    code = "invalid_schema"


class CheckTooLargeError(SchemaRefusedError):
    """The check used its step budget. The schema or the value is too large."""

    code = "check_too_large"


class _Budget:
    __slots__ = ("left",)

    def __init__(self, steps: int) -> None:
        self.left = steps


_BUDGET: ContextVar[_Budget | None] = ContextVar("hagent_schema_budget", default=None)


def _charge(steps: int) -> None:
    """Take ``steps`` from the budget of the current check."""
    budget = _BUDGET.get()
    if budget is None:
        # Each check runs through ``schema_errors``, which sets the budget.
        msg = "a schema check must run through schema_errors"
        raise SchemaRefusedError(msg)
    budget.left -= steps
    if budget.left < 0:
        msg = (
            f"the check of the value needs more than {MAX_CHECK_STEPS} steps; "
            "the schema or the value is too large"
        )
        raise CheckTooLargeError(msg)


@functools.lru_cache(maxsize=512)
def _matcher(pattern: str) -> Callable[[str], bool]:
    """The search function of ``pattern`` on the linear-time engine.

    Raise ``SchemaRefusedError`` for a pattern that the engine refuses.
    """
    if len(pattern) > MAX_PATTERN_CHARS:
        msg = f"a pattern has more than {MAX_PATTERN_CHARS} characters"
        raise SchemaRefusedError(msg)
    try:
        engine = SchemaValidator(
            core_schema.str_schema(pattern=pattern, regex_engine="rust-regex")
        )
    except CoreSchemaError as err:
        reason = str(err).strip().splitlines()[-1][:200]
        msg = (
            f"the pattern {pattern[:100]!r} is not supported ({reason}); "
            "look-around and back-references are not available"
        )
        raise SchemaRefusedError(msg) from err
    return engine.isinstance_python


def _search(pattern: str, text: str) -> bool:
    return _matcher(pattern)(text)


def _pattern(
    validator: Any, patrn: Any, instance: Any, schema: Any
) -> Iterator[ValidationError]:
    if not validator.is_type(instance, "string") or not isinstance(patrn, str):
        return
    if not _encodes(instance):
        yield ValidationError(
            "the text has a lone surrogate (an unpaired \\ud800-\\udfff "
            f"escape), so it cannot match {patrn[:200]!r}"
        )
        return
    try:
        if not _search(patrn, instance):
            yield ValidationError(f"{instance[:200]!r} does not match {patrn[:200]!r}")
    except SchemaRefusedError as err:
        yield ValidationError(str(err))


def _pattern_properties(
    validator: Any, patterns: Any, instance: Any, schema: Any
) -> Iterator[ValidationError]:
    if not validator.is_type(instance, "object"):
        return
    for patrn, subschema in patterns.items():
        for key, value in instance.items():
            try:
                found = _search(patrn, key)
            except SchemaRefusedError as err:
                yield ValidationError(str(err))
                return
            if found:
                yield from validator.descend(
                    value, subschema, path=key, schema_path=patrn
                )


def _additional(instance: Mapping[str, Any], schema: Mapping[str, Any]) -> list[str]:
    properties = schema.get("properties", {})
    patterns = list(schema.get("patternProperties", {}))
    return [
        key
        for key in instance
        if key not in properties and not any(_search(p, key) for p in patterns)
    ]


def _additional_properties(
    validator: Any, extra: Any, instance: Any, schema: Any
) -> Iterator[ValidationError]:
    if not validator.is_type(instance, "object"):
        return
    try:
        extras = _additional(instance, schema)
    except SchemaRefusedError as err:
        yield ValidationError(str(err))
        return
    if validator.is_type(extra, "object"):
        for key in extras:
            yield from validator.descend(instance[key], extra, path=key)
    elif not extra and extras:
        names = ", ".join(repr(k[:100]) for k in sorted(extras)[:10])
        yield ValidationError(f"additional properties are not allowed ({names})")


def _encodes(text: str) -> bool:
    try:
        text.encode()
    except UnicodeEncodeError:
        return False
    return True


def _canonical(value: Any) -> Any:
    """``value`` with each whole float as an int: in JSON Schema, 1 == 1.0."""
    if isinstance(value, bool):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, Mapping):
        return {k: _canonical(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_canonical(v) for v in value]
    return value


def _unique_items(
    validator: Any, unique: Any, instance: Any, schema: Any
) -> Iterator[ValidationError]:
    """``uniqueItems`` in linear time: the canonical JSON of each item in a set.

    ``true`` and ``1`` stay different, because their JSON is different.
    """
    if not unique or not validator.is_type(instance, "array"):
        return
    _charge(len(instance))
    seen: set[str] = set()
    for item in instance:
        try:
            key = json.dumps(_canonical(item), sort_keys=True)
        except (TypeError, ValueError) as err:
            msg = f"an item cannot be compared ({type(err).__name__})"
            yield ValidationError(msg)
            return
        if key in seen:
            yield ValidationError("the array has items that are not unique")
            return
        seen.add(key)


def _counted(
    keyword: Callable[[Any, Any, Any, Any], Any], steps: int
) -> Callable[[Any, Any, Any, Any], Any]:
    """``keyword``, which takes ``steps`` from the budget at each call."""

    def counted(validator: Any, value: Any, instance: Any, schema: Any) -> Any:
        _charge(steps)
        return keyword(validator, value, instance, schema)

    return counted


_KEYWORDS: dict[str, Any] = {
    **Draft202012Validator.VALIDATORS,
    "pattern": _pattern,
    "patternProperties": _pattern_properties,
    "additionalProperties": _additional_properties,
    "uniqueItems": _unique_items,
}

_SafeValidator: Any = validators.extend(  # type: ignore[no-untyped-call]
    Draft202012Validator,
    {
        key: _counted(fn, REF_STEPS if key in REF_KEYS else 1)
        for key, fn in _KEYWORDS.items()
    },
)


def _walk(schema: Any) -> Iterator[tuple[Mapping[str, Any], int]]:
    """Each object of ``schema`` with its depth, also in data values.

    Raise ``SchemaRefusedError`` for a schema deeper than the limit.
    """
    stack: list[tuple[Any, int]] = [(schema, 0)]
    while stack:
        item, depth = stack.pop()
        if depth > MAX_SCHEMA_DEPTH:
            msg = f"the schema is nested deeper than {MAX_SCHEMA_DEPTH} levels"
            raise SchemaRefusedError(msg)
        if isinstance(item, Mapping):
            yield item, depth
            # Also the data values (const, enum, default, examples and
            # unknown keywords): a local $ref can point into them.
            stack.extend((v, depth + 1) for v in item.values())
        elif isinstance(item, list):
            stack.extend((v, depth + 1) for v in item)


def _check_parts(schema: Mapping[str, Any]) -> None:
    unevaluated = False
    pattern_properties = False
    for item, depth in _walk(schema):
        if depth > 0 and isinstance(item.get("$schema"), str):
            msg = "only the root of the schema can name $schema"
            raise SchemaRefusedError(msg)
        for key in REF_KEYS:
            ref = item.get(key)
            if isinstance(ref, str) and not ref.startswith("#"):
                msg = (
                    f"{key} {ref[:100]!r} is not a local reference; only "
                    "references that start with # are allowed"
                )
                raise SchemaRefusedError(msg)
        patrn = item.get("pattern")
        if isinstance(patrn, str):
            _matcher(patrn)
        found = item.get("patternProperties")
        if isinstance(found, Mapping):
            pattern_properties = True
            for key in found:
                if isinstance(key, str):
                    _matcher(key)
        if "unevaluatedProperties" in item:
            unevaluated = True
    if unevaluated and pattern_properties:
        msg = "a schema cannot have both unevaluatedProperties and patternProperties"
        raise SchemaRefusedError(msg)


def safe_validator(schema: Any) -> Validator:
    """The safe validator of ``schema``. Raise ``SchemaRefusedError``."""
    if not isinstance(schema, Mapping):
        msg = "the schema must be a JSON object"
        raise SchemaRefusedError(msg)
    plain = dict(schema)
    dialect = plain.pop("$schema", None)
    if dialect is not None and dialect not in DIALECTS:
        msg = "the schema must use JSON Schema draft 2020-12"
        raise SchemaRefusedError(msg)
    try:
        size = len(json.dumps(plain, ensure_ascii=False))
    except (TypeError, ValueError, RecursionError) as err:
        msg = "the schema is not plain JSON"
        raise SchemaRefusedError(msg) from err
    if size > MAX_SCHEMA_CHARS:
        msg = f"the schema has {size} characters; the limit is {MAX_SCHEMA_CHARS}"
        raise SchemaRefusedError(msg)
    _check_parts(plain)
    try:
        Draft202012Validator.check_schema(plain)
    except SchemaError as err:
        msg = f"the schema is not valid: {err.message[:300]}"
        raise SchemaRefusedError(msg) from err
    except RecursionError as err:
        msg = "the schema is nested too deep"
        raise SchemaRefusedError(msg) from err
    validator: Validator = _SafeValidator(
        plain, registry=Registry(), format_checker=None
    )
    return validator


def schema_errors(
    validator: Validator, instance: Any, *, limit: int = 10
) -> list[ValidationError]:
    """At most ``limit`` errors of ``instance``, sorted by their path.

    Raise ``SchemaRefusedError`` when the schema cannot be applied: a local
    reference that does not resolve, a loop of references, or an internal
    error of jsonschema. Raise ``CheckTooLargeError`` when the check uses
    its step budget (``MAX_CHECK_STEPS``).
    """
    token = _BUDGET.set(_Budget(MAX_CHECK_STEPS))
    try:
        errors = list(islice(validator.iter_errors(instance), limit))
    except SchemaRefusedError:
        raise
    except Unresolvable as err:
        msg = f"a reference of the schema does not resolve: {str(err)[:200]}"
        raise SchemaRefusedError(msg) from err
    except RecursionError as err:
        msg = (
            "the check goes too deep: the value is nested too deep, or the "
            "references of the schema make a loop"
        )
        raise SchemaRefusedError(msg) from err
    except (TypeError, ValueError, KeyError, AttributeError) as err:
        msg = f"the schema cannot be applied: {type(err).__name__}"
        raise SchemaRefusedError(msg) from err
    finally:
        _BUDGET.reset(token)
    return sorted(errors, key=lambda e: [str(p) for p in e.absolute_path])
