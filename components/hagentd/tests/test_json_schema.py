"""Tests of the safe JSON schema validator (``json_schema.py``, review B1 of
TASK-66.8.4).

A schema never reaches jsonschema without the checks: no remote fetch, a
linear-time regular expression engine, a size limit and a clear refusal.
"""

from __future__ import annotations

import json
import socket
import time
from collections.abc import Iterator
from typing import Any

import pytest
from hagent_app.json_schema import (
    CheckTooLargeError,
    SchemaRefusedError,
    safe_validator,
    schema_errors,
)
from helpers.wait import check_step_budget

EVIL = "^(a+)+$"


def chain(levels: int = 30, keyword: str = "oneOf") -> dict[str, Any]:
    """A chain of ``$defs``: each level has two branches with ``$ref`` to the
    next level, so the work of a check doubles at each level."""
    defs: dict[str, Any] = {
        f"d{i}": {keyword: [{"$ref": f"#/$defs/d{i + 1}"}] * 2} for i in range(levels)
    }
    defs[f"d{levels}"] = {"type": "integer"}
    return {
        "type": "object",
        "$defs": defs,
        "properties": {"x": {"$ref": "#/$defs/d0"}},
    }


def _errors(schema: dict[str, Any], instance: Any) -> list[str]:
    return [e.message for e in schema_errors(safe_validator(schema), instance)]


def _refused(schema: Any, instance: Any = 1) -> str:
    with pytest.raises(SchemaRefusedError) as err:
        _errors(schema, instance)
    return str(err.value)


def _checked(value: Any, schema: dict[str, Any]) -> list[str]:
    """The errors of ``value`` as the field ``response`` of a result."""
    return _errors({"properties": {"response": schema}}, {"response": value})


@pytest.fixture
def listener() -> Iterator[socket.socket]:
    """A local TCP listener. A test checks that no connection waits."""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    server.setblocking(False)
    try:
        yield server
    finally:
        server.close()


def _no_connection(server: socket.socket) -> None:
    time.sleep(0.05)
    with pytest.raises(BlockingIOError):
        conn, _ = server.accept()
        conn.close()


@pytest.mark.parametrize(
    "schema",
    [
        {"$ref": "http://127.0.0.1:PORT/x"},
        {"$dynamicRef": "http://127.0.0.1:PORT/x"},
        {"$id": "http://127.0.0.1:PORT/root", "$ref": "x"},
        {"properties": {"a": {"$ref": "http://127.0.0.1:PORT/a#"}}},
    ],
)
def test_a_remote_ref_makes_no_request(
    listener: socket.socket, schema: dict[str, Any]
) -> None:
    """A remote $ref or $dynamicRef is refused, and the app sends no request
    to the listener."""
    port = str(listener.getsockname()[1])
    concrete = json.loads(json.dumps(schema).replace("PORT", port))
    assert "local reference" in _refused(concrete, {"a": 1})
    _no_connection(listener)


def test_a_pattern_schema_cannot_block_the_loop() -> None:
    """A backtracking pattern runs on the linear-time engine. With ``re``, the
    check of 40 characters takes hours, and the test hangs."""
    errors = _checked("a" * 40 + "!", {"type": "string", "pattern": EVIL})
    assert errors
    errors = _checked(
        {"a" * 40 + "!": 1},
        {"patternProperties": {EVIL: {"type": "string"}}},
    )
    assert errors == []
    errors = _checked(
        {"a" * 40 + "!": 1},
        {"patternProperties": {EVIL: {}}, "additionalProperties": False},
    )
    assert errors
    errors = _checked(
        {"a" * 40 + "!": 1}, {"propertyNames": {"pattern": EVIL}, "type": "object"}
    )
    assert errors


@pytest.mark.parametrize(
    ("schema", "words"),
    [
        ({"type": 5}, "not valid"),
        ({"pattern": "(?=a)b"}, "not supported"),
        ({"pattern": "(a)\\1"}, "not supported"),
        ({"patternProperties": {"(?<=a)b": {}}}, "not supported"),
        ({"pattern": "a" * 2000}, "characters"),
        ({"enum": ["x" * 70_000]}, "limit"),
        ({"$schema": "http://json-schema.org/draft-07/schema#"}, "2020-12"),
        (
            {"anyOf": [{"$schema": "https://json-schema.org/draft/2020-12/schema"}]},
            "root",
        ),
        (
            {"unevaluatedProperties": False, "patternProperties": {"a": {}}},
            "unevaluatedProperties",
        ),
        ({"$ref": "#/$defs/missing"}, "does not resolve"),
        ({"$ref": "#"}, "loop"),
        ("not an object", "JSON object"),
    ],
)
def test_an_invalid_schema_gives_a_clear_refusal(schema: Any, words: str) -> None:
    assert words in _refused(schema)


def test_a_deep_schema_is_refused() -> None:
    schema: dict[str, Any] = {"type": "string"}
    for _ in range(200):
        schema = {"not": schema}
    assert "deeper" in _refused(schema)


@pytest.mark.parametrize("where", ["const", "enum", "default", "examples", "x-data"])
def test_a_ref_into_a_data_value_cannot_reach_re(where: str) -> None:
    """A local $ref can point into a data value. The checks look there too,
    so the plain validator class (with ``re``) never runs."""
    inner_class: dict[str, Any] = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "string",
        "pattern": EVIL,
    }
    inner_pair: dict[str, Any] = {"patternProperties": {EVIL: {}}}
    wrap_list = where in {"enum", "examples"}
    pointer = f"#/{where}/0" if wrap_list else f"#/{where}"
    for inner, extra, instance in (
        (inner_class, {}, "a" * 40 + "!"),
        (inner_pair, {"unevaluatedProperties": False}, {"a" * 40 + "!": 1}),
    ):
        schema = {
            where: [inner] if wrap_list else inner,
            "allOf": [{"$ref": pointer}],
            **extra,
        }
        _refused(schema, instance)


# ------------------------------------------- TASK-66.8.4 re-review B1: budget


@pytest.mark.parametrize("keyword", ["anyOf"])
def test_the_step_budget_stops_a_branching_chain(keyword: str) -> None:
    """A 30-level chain would run for hours. The step budget refuses it,
    also through the helpers of ``unevaluatedProperties``."""
    check_step_budget()
    for schema in (
        chain(keyword=keyword),
        {**chain(keyword=keyword), "unevaluatedProperties": False},
    ):
        validator = safe_validator(schema)
        # anyOf stops at its first valid branch: give it a value that fails.
        value = {"x": "no"} if keyword == "anyOf" else {"x": 1}
        with pytest.raises(CheckTooLargeError) as err:
            schema_errors(validator, value)
        assert err.value.code == "check_too_large"
        assert "steps" in str(err.value)


def test_a_lone_surrogate_gives_a_clear_error() -> None:
    """N3: the Rust engine cannot read a lone surrogate. The error says so."""
    [message] = _errors({"pattern": "^.+$"}, "a\udc80b")
    assert "lone surrogate" in message
