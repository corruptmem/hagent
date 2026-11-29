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
- a schema that ``jsonschema`` cannot read, which gives an internal error.
  Each failure is a ``SchemaRefusedError`` with a clear message.

The checks look at each value of the schema, also at data values such as
``const``, ``enum`` and ``default``: a local ``$ref`` can point into them.
Formats are annotations only: no format checker runs.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Callable, Iterator, Mapping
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


_SafeValidator: Any = validators.extend(  # type: ignore[no-untyped-call]
    Draft202012Validator,
    {
        "pattern": _pattern,
        "patternProperties": _pattern_properties,
        "additionalProperties": _additional_properties,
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
    error of jsonschema.
    """
    try:
        errors = list(islice(validator.iter_errors(instance), limit))
    except Unresolvable as err:
        msg = f"a reference of the schema does not resolve: {str(err)[:200]}"
        raise SchemaRefusedError(msg) from err
    except RecursionError as err:
        msg = "the references of the schema make a loop"
        raise SchemaRefusedError(msg) from err
    except (TypeError, ValueError, KeyError, AttributeError) as err:
        msg = f"the schema cannot be applied: {type(err).__name__}"
        raise SchemaRefusedError(msg) from err
    return sorted(errors, key=lambda e: [str(p) for p in e.absolute_path])
