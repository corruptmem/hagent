"""Tests of the safe JSON schema validator (``json_schema.py``, review B1 of
TASK-66.8.4).

A schema never reaches jsonschema without the checks: no remote fetch, a
linear-time regular expression engine, a size limit and a clear refusal.
"""

from __future__ import annotations

import asyncio
import json
import socket
import time
from collections.abc import Iterator
from typing import Any

import pytest
from hagent_app import json_schema
from hagent_app.code import contract
from hagent_app.code.contract import ReturnedValue, check_result, check_result_async
from hagent_app.json_schema import SchemaRefusedError, safe_validator, schema_errors
from pydantic_ai.exceptions import UnexpectedModelBehavior
from referencing import Registry

EVIL = "^(a+)+$"


def _errors(schema: dict[str, Any], instance: Any) -> list[str]:
    return [e.message for e in schema_errors(safe_validator(schema), instance)]


def _refused(schema: Any, instance: Any = 1) -> str:
    with pytest.raises(SchemaRefusedError) as err:
        _errors(schema, instance)
    return str(err.value)


def _call(response: Any, schema: Any) -> contract.Checked:
    return check_result(
        ReturnedValue({"response": response}, "dict"),
        specs={},
        kind="call",
        request_schema=schema,
    )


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
    checked = _call({"a": 1}, concrete)
    assert checked.result is None
    assert checked.errors[0].code == "invalid_schema"
    _no_connection(listener)


def test_the_registry_fetches_nothing(listener: socket.socket) -> None:
    """The registry of the validator has no retrieval: also without the
    static check, a remote reference does not resolve and makes no
    request."""
    port = listener.getsockname()[1]
    for schema in (
        {"$ref": f"http://127.0.0.1:{port}/x"},
        {"$id": f"http://127.0.0.1:{port}/root", "$ref": "other"},
    ):
        validator = json_schema._SafeValidator(schema, registry=Registry())
        with pytest.raises(SchemaRefusedError):
            schema_errors(validator, 1)
    _no_connection(listener)


def test_a_pattern_schema_cannot_block_the_loop() -> None:
    """A backtracking pattern runs on the linear-time engine: the check of
    40 characters takes milliseconds, not hours."""
    start = time.monotonic()
    checked = _call("a" * 40 + "!", {"type": "string", "pattern": EVIL})
    assert time.monotonic() - start < 1.0
    assert checked.errors[0].code == "schema"
    start = time.monotonic()
    checked = _call(
        {"a" * 40 + "!": 1},
        {"patternProperties": {EVIL: {"type": "string"}}},
    )
    assert time.monotonic() - start < 1.0
    assert checked.result is not None
    start = time.monotonic()
    checked = _call(
        {"a" * 40 + "!": 1},
        {"patternProperties": {EVIL: {}}, "additionalProperties": False},
    )
    assert time.monotonic() - start < 1.0
    assert checked.errors[0].code == "schema"
    start = time.monotonic()
    checked = _call(
        {"a" * 40 + "!": 1}, {"propertyNames": {"pattern": EVIL}, "type": "object"}
    )
    assert time.monotonic() - start < 1.0
    assert checked.errors[0].code == "schema"


def test_patterns_keep_their_meaning() -> None:
    """``pattern`` searches (it is not anchored), as JSON Schema says."""
    assert _errors({"pattern": "b"}, "abc") == []
    assert _errors({"pattern": "^b"}, "abc") == ["'abc' does not match '^b'"]
    schema = {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "patternProperties": {"^x_": {"type": "integer"}},
        "additionalProperties": False,
    }
    assert _errors(schema, {"name": "n", "x_a": 1}) == []
    assert _errors(schema, {"x_a": "no"}) == ["'no' is not of type 'integer'"]
    assert len(_errors(schema, {"other": 1})) == 1
    # A property with the name "pattern" is no keyword.
    assert _errors({"properties": {"pattern": {"type": "string"}}}, {"pattern": 1})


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


def test_the_root_dialect_and_local_refs_are_allowed() -> None:
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$defs": {"n": {"type": "integer"}},
        "type": "object",
        "properties": {"n": {"$ref": "#/$defs/n"}},
        "required": ["n"],
    }
    assert _errors(schema, {"n": 1}) == []
    assert _errors(schema, {"n": "x"}) == ["'x' is not of type 'integer'"]
    # Formats are annotations: no format check (and no regex) runs.
    assert _errors({"format": "regex"}, "(a+)+(") == []


def test_check_result_refuses_an_invalid_schema_clearly() -> None:
    """The contract check gives a refusal, never an internal error."""
    checked = _call("x", {"type": 5})
    assert checked.result is None
    assert [e.code for e in checked.errors] == ["invalid_schema"]
    assert checked.errors[0].loc == ("response",)


async def test_the_result_check_runs_off_the_loop_with_a_time_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``check_result_async`` runs the check in a thread. A check that takes
    too long is a refusal, and the loop runs on in the meantime."""

    def slow(*_args: Any, **_kwargs: Any) -> contract.Checked:
        time.sleep(0.5)
        raise AssertionError

    monkeypatch.setattr(contract, "check_result", slow)
    monkeypatch.setattr(contract, "CHECK_SECONDS", 0.05)
    ticks = 0

    async def tick() -> None:
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.005)

    ticker = asyncio.create_task(tick())
    checked = await check_result_async(ReturnedValue({}, "dict"), specs={}, kind="call")
    ticker.cancel()
    assert [e.code for e in checked.errors] == ["check_timeout"]
    assert ticks >= 3


def test_the_pipeline_drops_a_refused_result_schema() -> None:
    """``pipeline/models.py`` keeps its rule: no validator for a schema that
    the app does not use."""
    from types import SimpleNamespace  # noqa: PLC0415

    from hagent_app.pipeline.models import _result_validator  # noqa: PLC0415

    def agent(schema: dict[str, Any]) -> Any:
        result = SimpleNamespace(type="structured", schema_=schema)
        return SimpleNamespace(definition=SimpleNamespace(result=result))

    assert _result_validator(agent({"$ref": "http://127.0.0.1:9/x"})) is None
    assert _result_validator(agent({"type": "object"})) is not None


def test_the_turn_runner_refuses_a_remote_result_schema() -> None:
    from types import SimpleNamespace  # noqa: PLC0415

    from hagent_app.turns.runner import _schema_validator  # noqa: PLC0415

    state: Any = SimpleNamespace(invalid_result=False)
    with pytest.raises(UnexpectedModelBehavior):
        _schema_validator({"$ref": "http://127.0.0.1:9/x"}, state)
    assert state.invalid_result is True
    assert _schema_validator(None, state) is None
    assert _schema_validator({"type": "object"}, state) is not None


@pytest.mark.parametrize("where", ["const", "enum", "default", "examples", "x-data"])
def test_a_ref_into_a_data_value_cannot_reach_re(where: str) -> None:
    """A local $ref can point into a data value. The checks look there too,
    so the plain validator class (with ``re``) never runs, and the refusal
    comes at once."""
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
        start = time.monotonic()
        _refused(schema, instance)
        assert time.monotonic() - start < 1.0
